# V2 estimated AWS costs

The management stack has many CloudFormation logical resources, but most are
permissions, routes, configurations and service integrations rather than billed
machines. **This is a planning estimate, not a forecast or a billing cap.**

Illustration on 30 December 2026, Europe (London), one V2 installation, one
m7i-flex.large Linux on-demand instance (2 vCPU, 8 GiB), 24 GiB gp3 root and
40 GiB gp3 workspace volumes at baseline performance. No NAT gateway, load
balancer, VPC endpoints, always-on EC2 controller, paid dedicated release KMS
key, or other always-running machine. Prices are in USD; confirm regional
prices and tax before deployment in the [AWS Pricing Calculator](https://calculator.aws/).

| Resource / service | Usage assumption | Estimated monthly cost |
|---|---|---:|
| EC2 workspace | 60 h at indicative $0.1107/h | $6.64 |
| EBS workspace disk | 40 GiB × indicative $0.0928/GiB-month | $3.71 |
| EBS root disk | 24 GiB × indicative $0.0928/GiB-month | $2.23 |
| Public IPv4 | 60 h × $0.005/h | $0.30 |
| Lambda (5 functions, aliases/versions) | ~43,200 baseline runner wakes in a 30-day month; updater only when needed; normal phone usage | Usually $0 within shared monthly Lambda allowances |
| EventBridge (1 rule) | One wake/minute | Negligible; no custom event bus or second polling rule |
| HTTP API Gateway (routes, integrations, auth, stage) | ~25,000 HTTP requests | ~$0.03 |
| DynamoDB (on demand + PITR) | Small state, bounded history, conditional read/write | ~$0.05–0.50 at modest usage; increases with item size and requests |
| S3 (private verified release staging/cache) | Small selected release files and retained versions | ~$0.01–0.05 |
| CloudWatch (5 log groups, 14-day retention) | Low-volume logs | ~$0–0.20 depending on shared allowances |
| Cognito user pool, client, admin membership, domain | One active native user, authenticator MFA, no SMS | Usually $0 within applicable MAU allowance |
| SSM Run Command, documents, Standard encrypted parameters | EC2, modest command and parameter usage | Usually $0; ordinary encryption operations may be metered |
| SNS completion emails | Optional, low volume | ~$0 |
| Optional total and Bedrock budgets | Installation-tagged monitoring alerts; account-wide opt-in only, no actions or paid reports | $0 |
| IAM, VPC, subnet, routing, Internet gateway, security group | No NAT, VPC endpoint or paid network attachment | $0 standing charge |
| Release KMS signing key | Not needed (immutable GitHub release checks) | $0 for a fresh V2 |

Estimated total at 60 runtime hours: **$13–14/month** before tax and optional
usage. Stopped the entire month with both disks retained: **$6–7**. Before
installing the EC2 workspace, only the data disk is provisioned; the root disk
does not yet exist. Both V1 and V2 installed separately have separate persistent
storage even when stopped. An existing retained legacy KMS key remains billed
until it is appropriately retired; do not delete it without a reviewed migration.

Additional costs are not included above:

- EBS snapshots are billed for stored changed blocks, and retained/restored
  volumes for provisioned size. A 40 GiB snapshot with all 40 GiB used could
  cost roughly $2/month at a $0.05/GiB-month rate (confirm region); another
  40 GiB gp3 disk costs roughly $3.71/month. Backup schedules are opt-in.
- AWS data transfer: the shared 100 GB monthly outbound internet allowance may
  cover ordinary use; additional traffic and other network patterns can bill.
- Amazon Ergo global on-demand inference at current published rates: $1 per
  million uncached input tokens, $3 per million output, $0.03 per million
  cached read and $1.25 per million cache write. For example 5M uncached input
  + 1M output = $8. External providers invoice separately.
- GitHub Actions/repository plan usage, commercial Tailscale plans, taxes/FX or
  unused AWS account resources are outside this V2 estimate.

The updater formerly polled every minute independently, even when nothing
needed updating. The single safety/lifecycle tick now invokes the separate
updater only for active update work or expired approval cleanup; hard runtime
limits remain unchanged. This avoids ~43,200 idle Lambda invocations and
corresponding database reads/month. Check the actual bill, not a resource count.
AWS budgets are delayed alerts, not ceilings; the runtime safeguard is not a
guarantee against unexpected AI, storage or other AWS charges.

References: [EC2](https://aws.amazon.com/ec2/pricing/on-demand/),
[EBS](https://aws.amazon.com/ebs/pricing/), [VPC](https://aws.amazon.com/vpc/pricing/),
[EventBridge](https://aws.amazon.com/eventbridge/pricing/),
[Lambda](https://aws.amazon.com/lambda/pricing/),
[HTTP API Gateway](https://aws.amazon.com/api-gateway/pricing/),
[DynamoDB](https://aws.amazon.com/dynamodb/pricing/),
[S3](https://aws.amazon.com/s3/pricing/),
[CloudWatch](https://aws.amazon.com/cloudwatch/pricing/),
[Cognito](https://aws.amazon.com/cognito/pricing/),
[Systems Manager](https://aws.amazon.com/systems-manager/pricing/),
[Budgets](https://aws.amazon.com/aws-cost-management/aws-budgets/pricing/),
[KMS](https://aws.amazon.com/kms/pricing/) and [Ergo](https://aws.amazon.com/products/ergo/pricing/).
