// Compile every Systems Manager allowedPattern using the same Go regexp
// engine as SSM Agent. No third-party modules or AWS credentials needed.
package main

import (
    "encoding/json"
    "fmt"
    "os"
    "regexp"
)

func main() {
    if len(os.Args) != 2 {
        panic("usage: go run tests/validate_ssm_patterns.go TEMPLATE")
    }
    data, err := os.ReadFile(os.Args[1])
    if err != nil { panic(err) }
    var template struct {
        Resources map[string]struct {
            Type string
            Properties struct {
                Content struct {
                    Parameters map[string]struct { AllowedPattern string }
                }
            }
        }
    }
    if err := json.Unmarshal(data, &template); err != nil { panic(err) }
    count := 0
    for name, resource := range template.Resources {
        if resource.Type != "AWS::SSM::Document" { continue }
        for param, definition := range resource.Properties.Content.Parameters {
            if definition.AllowedPattern == "" { panic(fmt.Sprintf("%s.%s has no allowedPattern",name,param)) }
            if _, err := regexp.Compile(definition.AllowedPattern); err != nil {
                panic(fmt.Sprintf("%s.%s: %v",name,param,err))
            }
            count++
        }
    }
    if count == 0 { panic("no SSM patterns checked") }
    fmt.Printf("Validated %d SSM parameter patterns using Go regexp\n",count)
}
