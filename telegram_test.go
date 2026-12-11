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
			var row signalRow
			row.setMessageFields(json.RawMessage(tt.raw), 0)
			if !reflect.DeepEqual(row.RulePass, tt.rule) || !reflect.DeepEqual(row.ModelPass, tt.model) {
				t.Fatalf("counts = (%+v, %+v), want (%+v, %+v)", row.RulePass, row.ModelPass, tt.rule, tt.model)
			}
		})
	}
}

func TestSignalRowStrategyType(t *testing.T) {
	tests := []struct {
		name        string
		raw         string
		targetCount int
		want        string
	}{
		{"explicit range with three targets", `{"text":"做空BTCUSDT\n震荡策略"}`, 3, `"range"`},
		{"explicit trend in formatted message", `{"text":["做多BTCUSDT\n",{"text":"趋势策略"}]}`, 2, `"trend"`},
		{"two targets without label", `{"text":"做空BTCUSDT"}`, 2, `"range"`},
		{"three targets without label", `{"text":"做多BTCUSDT"}`, 3, `"trend"`},
		{"one target without label", `{"text":"做多BTCUSDT"}`, 1, `null`},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			var row signalRow
			row.setMessageFields(json.RawMessage(tt.raw), tt.targetCount)
			value, err := json.Marshal(row.StrategyType)
			if err != nil || string(value) != tt.want {
				t.Fatalf("strategy type = %s, err = %v, want %s", value, err, tt.want)
			}
		})
	}
}
