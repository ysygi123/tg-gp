package main

import (
	"encoding/json"
	"reflect"
	"testing"
)

func TestTelegramPassCounts(t *testing.T) {
	tests := []struct {
		name  string
		raw   string
		rule  *passCount
		model *passCount
	}{
		{
			name:  "export with formatted fragments",
			raw:   `{"text":["规则",{"type":"bold","text":"通过（1/2）"},"\n模型通过 ( 0 / 4 )"]}`,
			rule:  &passCount{Passed: 1, Total: 2},
			model: &passCount{Passed: 0, Total: 4},
		},
		{
			name:  "string with only model count",
			raw:   `"模型通过（2/4）"`,
			model: &passCount{Passed: 2, Total: 4},
		},
		{
			name: "array with invalid model count",
			raw:  `["规则通过（2/2）", "\n模型通过（5/4）"]`,
			rule: &passCount{Passed: 2, Total: 2},
		},
		{
			name: "zero total and overflowing count",
			raw:  `{"text":"规则通过（0/0）\n模型通过（18446744073709551616/18446744073709551616）"}`,
		},
		{
			name: "old message without counts",
			raw:  `{"text":"🔴做空BTCUSDT.P\n震荡策略"}`,
		},
		{
			name: "unsupported message text",
			raw:  `{"text":123}`,
		},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			rule, model := telegramPassCounts(json.RawMessage(tt.raw))
			if !reflect.DeepEqual(rule, tt.rule) || !reflect.DeepEqual(model, tt.model) {
				t.Fatalf("counts = (%+v, %+v), want (%+v, %+v)", rule, model, tt.rule, tt.model)
			}
		})
	}
}
