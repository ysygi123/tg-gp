package main

import (
	"context"
	"database/sql"
	"encoding/json"
	"errors"
	"net/http"
	"strings"
)

type winRateGroup struct {
	All       signalGroupCounts `json:"all"`
	Qualified signalGroupCounts `json:"qualified"`
}

func (group *winRateGroup) record(counts outcomeCounts, cancelled int, qualifies bool) {
	group.All.record(counts, cancelled)
	if qualifies {
		group.Qualified.record(counts, cancelled)
	}
}

type winRateStats struct {
	signalScope
	BacktestRun   string          `json:"backtest_run_id,omitempty"`
	Overall       winRateGroup    `json:"overall"`
	Bands         [5]winRateGroup `json:"bands"`
	NoHistory     winRateGroup    `json:"no_history"`
	MissingScores int             `json:"missing_scores"`
}

func (app *application) listWinRateStats(w http.ResponseWriter, r *http.Request) {
	query := r.URL.Query()
	scope, err := app.signalScope(query)
	if err != nil {
		writeError(w, http.StatusBadRequest, err.Error())
		return
	}
	requested := query.Get("backtest_run_id")
	if requested != "" && !trainingRunID.MatchString(requested) {
		writeError(w, http.StatusBadRequest, "无效的回测批次 ID")
		return
	}
	stats, err := app.queryWinRateStats(r.Context(), scope, requested)
	if errors.Is(err, errBacktestNotFound) {
		writeError(w, http.StatusNotFound, err.Error())
		return
	}
	if err != nil {
		serverError(w, err)
		return
	}
	writeJSON(w, http.StatusOK, stats)
}

func (app *application) queryWinRateStats(ctx context.Context, scope signalScope, requested string) (winRateStats, error) {
	stats := winRateStats{signalScope: scope}
	tx, err := app.db.BeginTx(ctx, &sql.TxOptions{ReadOnly: true, Isolation: sql.LevelRepeatableRead})
	if err != nil {
		return stats, err
	}
	defer tx.Rollback()

	stats.BacktestRun, err = resolveBacktestRun(ctx, tx, requested)
	if err != nil {
		return stats, err
	}
	history, err := querySymbolStats(ctx, tx, "", nil, "totals.gp_name")
	if err != nil {
		return stats, err
	}
	bySymbol := make(map[string]outcomeCounts, len(history))
	for _, item := range history {
		bySymbol[strings.ToUpper(item.Name)] = item.outcomeCounts
	}

	where, args := scope.sqlFilter()
	fields := `, NULL, NULL FROM gp_data g`
	if stats.BacktestRun != "" {
		fields = `, JSON_EXTRACT(b.detail, '$.scores'), JSON_EXTRACT(b.detail, '$.reference_scores')
			FROM gp_data g LEFT JOIN ml_backtest_signals b ON b.run_id = ? AND b.signal_id = g.id`
		args = append([]any{stats.BacktestRun}, args...)
	}
	rows, err := tx.QueryContext(ctx, `SELECT g.gp_name, IF(g.is_cancle = 1, 1, 0), `+outcomeFlags+fields+where, args...)
	if err != nil {
		return stats, err
	}
	defer rows.Close()
	for rows.Next() {
		var symbol string
		var cancelled int
		var counts outcomeCounts
		var test, reference []byte
		scan := append([]any{&symbol, &cancelled}, counts.scanFields()...)
		if err := rows.Scan(append(scan, &test, &reference)...); err != nil {
			return stats, err
		}
		complete, qualifies := winRateModelScores(test, reference)
		if !complete {
			stats.MissingScores++
		}
		stats.Overall.record(counts, cancelled, qualifies)
		group := &stats.NoHistory
		if band := tp1WinRateBand(bySymbol[strings.ToUpper(symbol)]); band >= 0 {
			group = &stats.Bands[band]
		}
		group.record(counts, cancelled, qualifies)
	}
	if err := rows.Err(); err != nil {
		return stats, err
	}
	return stats, tx.Commit()
}

func tp1WinRateBand(history outcomeCounts) int {
	if history.TP1Count == 0 {
		return -1
	}
	return min(4, history.TP1Hits*5/history.TP1Count)
}

func winRateModelScores(test, reference []byte) (complete, qualifies bool) {
	// A missing or invalid score stays nil and may have a valid reference score.
	var testScores, referenceScores map[string]json.RawMessage
	_ = json.Unmarshal(test, &testScores)
	_ = json.Unmarshal(reference, &referenceScores)
	qualifies = true
	for _, model := range []string{"klines", "positioning", "channel"} {
		value := modelProbability(testScores[model])
		if value == nil {
			value = modelProbability(referenceScores[model])
		}
		if value == nil {
			return false, false
		}
		qualifies = qualifies && *value > 0.6
	}
	return true, qualifies
}

func modelProbability(raw json.RawMessage) *float64 {
	var value *float64
	if json.Unmarshal(raw, &value) != nil || value == nil || *value < 0 || *value > 1 {
		return nil
	}
	return value
}
