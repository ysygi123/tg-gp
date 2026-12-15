package main

import (
	"encoding/json"
	"errors"
	"net/http"

	"github.com/go-sql-driver/mysql"
)

type backtestView struct {
	ID        string           `json:"id"`
	CreatedAt int64            `json:"created_at"`
	Settings  backtestSettings `json:"settings"`
	Report    backtestReport   `json:"report"`
}

type backtestSettings struct {
	ImplementationVersion int                     `json:"implementation_version,omitempty"`
	StartDate             string                  `json:"start_date"`
	EndDate               string                  `json:"end_date"`
	EntryMinutes          int                     `json:"entry_minutes"`
	HoldMinutes           *int                    `json:"hold_minutes"`
	FeeBPS                float64                 `json:"fee_bps"`
	SlippageBPS           float64                 `json:"slippage_bps"`
	HighNotional          float64                 `json:"high_notional_u"`
	LowNotional           float64                 `json:"low_notional_u"`
	Replay                *backtestReplaySettings `json:"replay,omitempty"`
}

type backtestReplaySettings struct {
	BaseRunID string   `json:"base_run_id"`
	StartDate string   `json:"start_date"`
	EndDate   string   `json:"end_date"`
	Variants  []string `json:"variants,omitempty"`
}

type backtestReport struct {
	SignalCount          int                             `json:"signal_count"`
	MarketCount          int                             `json:"market_count"`
	TestStart            string                          `json:"test_start"`
	StatusCounts         map[string]int                  `json:"replay_status_counts"`
	ReferenceScoreCounts map[string]int                  `json:"reference_score_counts,omitempty"`
	Variants             map[string]backtestModelMetrics `json:"variants"`
	Replay               *backtestReplaySummary          `json:"replay,omitempty"`
}

type backtestReplaySummary struct {
	SignalCount          int            `json:"signal_count"`
	ReferenceScoreCounts map[string]int `json:"reference_score_counts"`
}

type backtestModelMetrics struct {
	Test               backtestMetrics                     `json:"test"`
	MatchedTest        *backtestMetrics                    `json:"matched_test,omitempty"`
	ByStrategy         map[string]backtestStrategyMetrics  `json:"by_strategy,omitempty"`
	HighOnlyCutoffs    *map[string]float64                 `json:"high_only_cutoffs,omitempty"`
	HighOnlyValidation map[string]backtestCutoffValidation `json:"high_only_validation,omitempty"`
}

type backtestCutoffValidation struct {
	TestedCutoffs        int `json:"tested_cutoffs"`
	EnoughSamplesCutoffs int `json:"enough_samples_cutoffs"`
	ProfitableCutoffs    int `json:"profitable_cutoffs"`
	QualifiedCutoffs     int `json:"qualified_cutoffs"`
}

type backtestStrategyMetrics struct {
	AllFollow      backtestTradeStats `json:"all_follow"`
	HighScoresOnly backtestTradeStats `json:"high_scores_only"`
}

type backtestMetrics struct {
	Samples        int                 `json:"samples"`
	AllFollow      backtestTradeStats  `json:"all_follow"`
	ScoreSizing    backtestTradeStats  `json:"score_sizing"`
	HighScoresOnly backtestTradeStats  `json:"high_scores_only"`
	Above60        *backtestTradeStats `json:"above_60,omitempty"`
}

type backtestTradeStats struct {
	Trades           int                                `json:"trades"`
	WinRate          *float64                           `json:"win_rate"`
	StopRate         *float64                           `json:"stop_rate"`
	NetPnL           float64                            `json:"net_pnl_u"`
	MaxDrawdown      float64                            `json:"realized_max_drawdown_u"`
	TakeProfitLevels map[string]backtestTakeProfitStats `json:"take_profit_levels,omitempty"`
}

type backtestTakeProfitStats struct {
	Count int      `json:"count"`
	Hits  int      `json:"hits"`
	Rate  *float64 `json:"rate"`
}

func (app *application) listBacktests(w http.ResponseWriter, r *http.Request) {
	response := struct {
		Items []backtestView `json:"items"`
	}{Items: []backtestView{}}
	rows, err := app.db.QueryContext(r.Context(), `
		SELECT id, FLOOR(UNIX_TIMESTAMP(created_at)), settings, report
		FROM ml_backtest_runs
		ORDER BY created_at DESC, id DESC
		LIMIT 20`)
	if err != nil {
		var databaseError *mysql.MySQLError
		if errors.As(err, &databaseError) && databaseError.Number == 1146 {
			writeJSON(w, http.StatusOK, response)
			return
		}
		serverError(w, err)
		return
	}
	defer rows.Close()

	for rows.Next() {
		var item backtestView
		var settings, report []byte
		if err := rows.Scan(&item.ID, &item.CreatedAt, &settings, &report); err != nil {
			serverError(w, err)
			return
		}
		if err := json.Unmarshal(settings, &item.Settings); err != nil {
			serverError(w, err)
			return
		}
		if err := json.Unmarshal(report, &item.Report); err != nil {
			serverError(w, err)
			return
		}
		response.Items = append(response.Items, item)
	}
	if err := rows.Err(); err != nil {
		serverError(w, err)
		return
	}
	writeJSON(w, http.StatusOK, response)
}
