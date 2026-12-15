package main

import (
	"bytes"
	"encoding/json"
	"slices"
	"testing"
)

func TestTrainingVariants(t *testing.T) {
	for _, name := range []string{"klines", "positioning", "channel", "grouped"} {
		if !validTrainingVariant(name) {
			t.Errorf("rejected model %q", name)
		}
	}
	for _, name := range []string{"", "all", "GROUPED", "klines,grouped", "unknown"} {
		if validTrainingVariant(name) {
			t.Errorf("accepted invalid model %q", name)
		}
	}
}

func TestGroupedBacktestSummary(t *testing.T) {
	data := []byte(`{
		"settings": {"implementation_version":13, "replay":{"variants":["grouped"]}},
		"report": {"variants":{"grouped":{
			"test":{"samples":80, "above_60":{"trades":24, "win_rate":0.75}},
			"matched_test":{"samples":70, "above_60":{"trades":20, "win_rate":0.70}}
		}}}
	}`)
	var view backtestView
	if err := json.Unmarshal(data, &view); err != nil {
		t.Fatal(err)
	}
	settings := view.Settings
	if settings.ImplementationVersion != 13 || settings.Replay == nil ||
		!slices.Equal(settings.Replay.Variants, []string{"grouped"}) {
		t.Fatalf("unexpected settings: %+v", settings)
	}
	grouped, ok := view.Report.Variants["grouped"]
	if !ok || len(view.Report.Variants) != 1 || grouped.MatchedTest == nil {
		t.Fatalf("unexpected variants: %+v", view.Report.Variants)
	}
	full, matched := grouped.Test.Above60, grouped.MatchedTest.Above60
	if full == nil || full.Trades != 24 || full.WinRate == nil || *full.WinRate != .75 ||
		matched == nil || matched.Trades != 20 || matched.WinRate == nil || *matched.WinRate != .70 {
		t.Fatalf("unexpected above_60 values: %+v, %+v", full, matched)
	}
}

func TestLegacyBacktestSummaryOmitsNewFields(t *testing.T) {
	var view backtestView
	if err := json.Unmarshal([]byte(`{
		"settings":{"replay":{"base_run_id":"original"}},
		"report":{"variants":{"klines":{"test":{"samples":42}}}}
	}`), &view); err != nil {
		t.Fatal(err)
	}
	body, err := json.Marshal(view)
	if err != nil {
		t.Fatal(err)
	}
	if bytes.Contains(body, []byte(`"above_60"`)) || bytes.Contains(body, []byte(`"implementation_version"`)) ||
		bytes.Count(body, []byte(`"variants"`)) != 1 {
		t.Fatalf("unexpected new fields in legacy summary: %s", body)
	}
}
