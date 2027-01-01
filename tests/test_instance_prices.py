"""Regional price catalogue and embedded icon contracts; no live AWS requests."""
import base64
from datetime import timedelta
import json
from pathlib import Path
import re
import struct
import unittest
from unittest.mock import Mock

from clouddev.config import INSTANCE_TYPES
from clouddev.features import DEFAULT
from clouddev.runner import Workspace, step
from test_management import NOW, state
from test_features import workspace


def product(size, price, family="Compute Instance"):
    return json.dumps({"product":{"productFamily":family,"attributes":{"instanceType":size}},
        "terms":{"OnDemand":{"term":{"priceDimensions":{"rate":{"unit":"Hrs","beginRange":"0",
        "endRange":"Inf","pricePerUnit":{"USD":str(price)}}}}}}})


class InstancePrices(unittest.TestCase):
    def test_bounded_filter_and_unambiguous_prices(self):
        pricing=Mock()
        pricing.get_products.side_effect=[
            {"PriceList":[product("t3a.medium",0.0425),product("t3.large",0.09)],"NextToken":"next"},
            {"PriceList":[product("t3.large",0.0944),product("t3a.2xlarge",0.3398),product("t2.micro",0.001),
                product("t3a.large",0.005,"CPU Credits"),product("m7i-flex.large","NaN")]}]
        w=Workspace(None,None,{"INSTALLATION":"x","VOLUME":"v"},None,pricing=pricing)
        self.assertEqual(w.instance_prices("eu-west-2"),{"t3a.medium":0.0425,"t3a.2xlarge":0.3398})
        fields={f["Field"]:f for f in pricing.get_products.call_args_list[0].kwargs["Filters"]}
        self.assertEqual(fields["regionCode"]["Value"],"eu-west-2")
        self.assertEqual(fields["operatingSystem"]["Value"],"Linux")
        self.assertEqual(fields["tenancy"]["Value"],"Shared")
        self.assertEqual(fields["instanceType"]["Type"],"ANY_OF")
        self.assertEqual(set(fields["instanceType"]["Value"].split(",")),INSTANCE_TYPES)
        self.assertEqual(pricing.get_products.call_args.kwargs["NextToken"],"next")

    def test_incomplete_pages_never_return_partial_prices(self):
        pricing=Mock()
        pricing.get_products.return_value={"PriceList":[product("t3a.medium",0.0425)],"NextToken":"more"}
        w=Workspace(None,None,{"INSTALLATION":"x","VOLUME":"v"},None,pricing=pricing)
        self.assertEqual(w.instance_prices("eu-west-2"),{})
        self.assertEqual(pricing.get_products.call_count,3)

    def test_once_daily_catalogue_even_before_install(self):
        s=state();s["features"]=DEFAULT|{"sizing_advice":False}
        w=workspace();w.owned_instances.return_value=None;w.env["PRICE_LOOKUP"]="true"
        w.instance_prices.return_value={"m7i-flex.large":0.1107,"t3a.medium":0.0425,"t3.2xlarge":0.3776}
        w.gp3_price.return_value=0.0928
        updated=step(s,w,NOW)
        self.assertEqual(updated["compute_catalog"]["region"],"eu-west-2")
        self.assertEqual(updated["compute_catalog"]["prices"],w.instance_prices.return_value)
        self.assertEqual(updated["compute_price_usd"],0.1107)
        self.assertEqual(updated["compute_alternatives"],{})
        w.instance_prices.assert_called_once_with("eu-west-2")
        updated=step(updated,w,NOW+timedelta(minutes=1))
        self.assertEqual(w.instance_prices.call_count,1)
        w.instance_prices.side_effect=RuntimeError("Price service temporarily unavailable")
        updated=step(updated,w,NOW+timedelta(days=1,minutes=1))
        self.assertEqual(updated["compute_catalog"]["checked_at"],NOW.isoformat())
        self.assertEqual(w.instance_prices.call_count,2)

    def test_icon_manifest_and_apple_touch_icon_sizes(self):
        root=Path(__file__).resolve().parents[1]/"controller"
        manifest=json.loads((root/"manifest.webmanifest").read_text())
        html=(root/"index.html").read_text()
        def dimensions(uri):
            self.assertTrue(uri.startswith("data:image/png;base64,"))
            png=base64.b64decode(uri.split(",",1)[1],validate=True)
            self.assertEqual(png[:8],b"\x89PNG\r\n\x1a\n")
            return struct.unpack(">II",png[16:24])
        self.assertEqual({icon["sizes"]:dimensions(icon["src"]) for icon in manifest["icons"]},
                         {"192x192":(192,192),"512x512":(512,512)})
        touch=re.search(r'<link rel="apple-touch-icon" sizes="180x180" href="([^"]+)"',html)
        self.assertIsNotNone(touch)
        self.assertEqual(dimensions(touch.group(1)),(180,180))
        self.assertIn('<img class="logo"',html)
