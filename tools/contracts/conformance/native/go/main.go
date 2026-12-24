// Decodes and re-encodes each case through the generated Go model. No network.
package main

import (
	"encoding/json"
	"os"

	"vuoro.invalid/edge"
)

func main() {
	var cases map[string]string
	if err := json.NewDecoder(os.Stdin).Decode(&cases); err != nil {
		panic(err)
	}
	report := map[string]*string{}
	for name, raw := range cases {
		var value edge.EdgeInput
		report[name] = nil
		if json.Unmarshal([]byte(raw), &value) == nil {
			encoded, err := json.Marshal(value)
			if err != nil {
				panic(err)
			}
			text := string(encoded)
			report[name] = &text
		}
	}
	if err := json.NewEncoder(os.Stdout).Encode(report); err != nil {
		panic(err)
	}
}
