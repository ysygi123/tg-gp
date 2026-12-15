package main

import "testing"

func TestTP1WinRateBand(t *testing.T) {
	for _, tc := range []struct{ hits, count, want int }{
		{0, 0, -1}, {0, 100, 0}, {19, 100, 0}, {20, 100, 1}, {39, 100, 1},
		{40, 100, 2}, {59, 100, 2}, {60, 100, 3}, {79, 100, 3}, {80, 100, 4}, {100, 100, 4},
	} {
		if got := tp1WinRateBand(outcomeCounts{TP1Hits: tc.hits, TP1Count: tc.count}); got != tc.want {
			t.Errorf("%d/%d: got band %d, want %d", tc.hits, tc.count, got, tc.want)
		}
	}
}

func TestWinRateModelScores(t *testing.T) {
	for _, tc := range []struct {
		name, test, reference string
		complete, qualifies   bool
	}{
		{"mix test and reference", `{"klines":0.601,"positioning":null}`, `{"positioning":0.61,"channel":1}`, true, true},
		{"test score takes precedence", `{"klines":0.59}`, `{"klines":0.9,"positioning":0.7,"channel":0.7}`, true, false},
		{"exactly sixty percent", `null`, `{"klines":0.6,"positioning":0.7,"channel":0.7}`, true, false},
		{"one score missing", `{"klines":0.7,"positioning":0.7}`, `null`, false, false},
		{"grouped does not replace channel", `{"klines":0.7,"positioning":0.7}`, `{"grouped":0.9}`, false, false},
		{"grouped below threshold", `{"klines":0.7,"positioning":0.7,"channel":0.7,"grouped":0.3}`, `null`, true, true},
		{"no scores", ``, ``, false, false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			complete, qualifies := winRateModelScores([]byte(tc.test), []byte(tc.reference))
			if complete != tc.complete || qualifies != tc.qualifies {
				t.Errorf("got (%t, %t), want (%t, %t)", complete, qualifies, tc.complete, tc.qualifies)
			}
		})
	}
}
