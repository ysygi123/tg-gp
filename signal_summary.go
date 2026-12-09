package main

import (
	"context"
	"database/sql"
)

type signalGroupCounts struct {
	outcomeCounts
	Total       int `json:"total"`
	CancelCount int `json:"cancel_count"`
}

func (group *signalGroupCounts) record(counts outcomeCounts, cancelled int) {
	group.Total++
	group.CancelCount += cancelled
	group.add(counts)
}

type signalSummary struct {
	Overall             signalGroupCounts                        `json:"overall"`
	ByDirection         map[string]*signalGroupCounts            `json:"by_direction"`
	ByStrategy          map[string]*signalGroupCounts            `json:"by_strategy"`
	ByStrategyDirection map[string]map[string]*signalGroupCounts `json:"by_strategy_direction"`
}

func querySignalSummary(ctx context.Context, tx *sql.Tx, where string, args []any) (*signalSummary, error) {
	rows, err := tx.QueryContext(ctx, `
		SELECT g.messages, IF(g.is_cancle = 1, 1, 0),
		       IF(g.tp1 <> 0, 1, 0) + IF(g.tp2 <> 0, 1, 0) + IF(g.tp3 <> 0, 1, 0),
		       `+outcomeFlags+`
		FROM gp_data g`+where, args...)
	if err != nil {
		return nil, err
	}
	defer rows.Close()

	stats := &signalSummary{
		ByDirection: map[string]*signalGroupCounts{"long": {}, "short": {}},
		ByStrategy:  map[string]*signalGroupCounts{"range": {}, "trend": {}},
		ByStrategyDirection: map[string]map[string]*signalGroupCounts{
			"range": {"long": {}, "short": {}},
			"trend": {"long": {}, "short": {}},
		},
	}
	for rows.Next() {
		var raw []byte
		var cancelled, targetCount int
		var counts outcomeCounts
		if err := rows.Scan(append([]any{&raw, &cancelled, &targetCount}, counts.scanFields()...)...); err != nil {
			return nil, err
		}
		text, _ := telegramMessageText(raw)
		direction := directionFromText(text)
		strategy := strategyFromText(text, targetCount)
		stats.Overall.record(counts, cancelled)
		if group := stats.ByDirection[direction]; group != nil {
			group.record(counts, cancelled)
		}
		if group := stats.ByStrategy[strategy]; group != nil {
			group.record(counts, cancelled)
		}
		if group := stats.ByStrategyDirection[strategy][direction]; group != nil {
			group.record(counts, cancelled)
		}
	}
	return stats, rows.Err()
}
