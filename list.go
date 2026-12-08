package main

import (
	"database/sql"
	"encoding/json"
	"errors"
	"net/http"
	"net/url"
	"strconv"
	"time"
)

const dayFormat = "2006-01-02"

type signalRow struct {
	ID             int             `json:"id"`
	Date           string          `json:"date"`
	DateTime       *string         `json:"datetime"`
	MessageID      int             `json:"messsage_id"`
	Messages       json.RawMessage `json:"messages"`
	Name           string          `json:"gp_name"`
	SequenceScore  string          `json:"xuliezhuangtai_score"`
	TechnicalScore string          `json:"jishupingji_score"`
	AIScore        string          `json:"ai_score"`
	IsFail         *int            `json:"is_fail"`
	TP1            string          `json:"tp1"`
	TP2            string          `json:"tp2"`
	TP3            string          `json:"tp3"`
	Stop           string          `json:"zs"`
	Entry          string          `json:"rc"`
	IsTP1          int             `json:"is_tp1"`
	IsTP2          int             `json:"is_tp2"`
	IsTP3          int             `json:"is_tp3"`
	IsCancel       int             `json:"is_cancle"`
	Backtest       json.RawMessage `json:"backtest,omitempty"`
}

type signalPage struct {
	BacktestRun      string      `json:"backtest_run_id,omitempty"`
	BacktestStopLoss *int        `json:"backtest_stop_loss,omitempty"`
	Today            string      `json:"today"`
	StartDate        string      `json:"start_date"`
	EndDate          string      `json:"end_date"`
	Page             int         `json:"page"`
	PageSize         int         `json:"page_size"`
	Total            int         `json:"total"`
	TakeProfit       int         `json:"take_profit"`
	StopLoss         int         `json:"stop_loss"`
	Items            []signalRow `json:"items"`
}

func dateBounds(query url.Values, today string) (string, string, error) {
	day := query.Get("date")
	start := query.Get("start_date")
	end := query.Get("end_date")
	switch {
	case day != "" && (start != "" || end != ""):
		return "", "", errors.New("请选择单日或日期范围")
	case day != "":
		start, end = day, day
	case start == "" && end == "":
		start, end = today, today
	case start == "" || end == "":
		return "", "", errors.New("日期范围需要填写开始和结束日期")
	}

	for _, date := range []string{start, end} {
		parsed, err := time.Parse(dayFormat, date)
		if err != nil || parsed.Year() < 1000 || parsed.Format(dayFormat) != date {
			return "", "", errors.New("请输入有效日期，格式为 YYYY-MM-DD")
		}
	}
	if start > end {
		return "", "", errors.New("结束日期必须等于或晚于开始日期")
	}
	return start, end, nil
}

func (app *application) listSignals(w http.ResponseWriter, r *http.Request) {
	query := r.URL.Query()
	today := time.Now().In(app.location).Format(dayFormat)
	backtestRun := query.Get("backtest_run_id")
	if backtestRun != "" && !trainingRunID.MatchString(backtestRun) {
		writeError(w, http.StatusBadRequest, "无效的回测批次 ID")
		return
	}
	start, end, err := dateBounds(query, today)
	if err != nil {
		writeError(w, http.StatusBadRequest, err.Error())
		return
	}

	page := 0
	if raw := query.Get("page"); raw != "" {
		page, err = strconv.Atoi(raw)
		if err != nil || page < 1 {
			writeError(w, http.StatusBadRequest, "页码必须是正整数")
			return
		}
	}
	pageSize := 40
	if raw := query.Get("page_size"); raw != "" {
		pageSize, err = strconv.Atoi(raw)
		if err != nil || pageSize < 1 {
			writeError(w, http.StatusBadRequest, "每页条数必须是正整数")
			return
		}
		page = max(1, page)
	}

	result, err := app.querySignals(r, signalPage{
		Today: today, StartDate: start, EndDate: end, Page: page, PageSize: pageSize,
		BacktestRun: backtestRun, Items: []signalRow{},
	})
	if err != nil {
		serverError(w, err)
		return
	}
	writeJSON(w, http.StatusOK, result)
}

func (app *application) querySignals(r *http.Request, result signalPage) (signalPage, error) {
	ctx := r.Context()
	tx, err := app.db.BeginTx(ctx, &sql.TxOptions{ReadOnly: true, Isolation: sql.LevelRepeatableRead})
	if err != nil {
		return result, err
	}
	defer tx.Rollback()

	err = tx.QueryRowContext(ctx, `
		SELECT COUNT(*),
		       COUNT(CASE WHEN is_tp1 = 1 OR is_tp2 = 1 OR is_tp3 = 1 THEN 1 END),
		       COUNT(CASE WHEN is_fail = 1 THEN 1 END)
		FROM gp_data
		WHERE date BETWEEN ? AND ?`, result.StartDate, result.EndDate).
		Scan(&result.Total, &result.TakeProfit, &result.StopLoss)
	if err != nil {
		return result, err
	}

	if result.BacktestRun != "" {
		var count int
		err := tx.QueryRowContext(ctx, `
			SELECT COUNT(*) FROM ml_backtest_signals b
			JOIN gp_data g ON g.id = b.signal_id
			WHERE b.run_id = ? AND g.date BETWEEN ? AND ? AND b.status = 'settled'
				AND `+backtestStopHitSQL, result.BacktestRun, result.StartDate, result.EndDate).Scan(&count)
		if err != nil {
			return result, err
		}
		result.BacktestStopLoss = &count
	}

	query := `
		SELECT g.id, g.date, g.datetime, g.messsage_id, g.messages, g.gp_name,
		       g.xuliezhuangtai_score, g.jishupingji_score, g.ai_score,
		       g.is_fail, g.tp1, g.tp2, g.tp3, g.zs, g.rc, g.is_tp1, g.is_tp2, g.is_tp3, g.is_cancle`
	var args []any
	if result.BacktestRun != "" {
		query += `, IF(b.signal_id IS NULL, NULL, JSON_OBJECT(
			'status', b.status,
			'stop_hit', CAST(CASE
				WHEN b.status <> 'settled' THEN 'null'
				WHEN ` + backtestStopHitSQL + ` THEN 'true'
				ELSE 'false'
			END AS JSON),
			'net_return', b.net_return,
			'strategy_type', JSON_EXTRACT(b.detail, '$.strategy_type'),
			'channel_format', JSON_EXTRACT(b.detail, '$.channel_format'),
			'scores', JSON_EXTRACT(b.detail, '$.scores'),
			'reference_scores', JSON_EXTRACT(b.detail, '$.reference_scores'),
			'split', JSON_EXTRACT(b.detail, '$.split'),
			'original_signal_ms', JSON_EXTRACT(b.detail, '$.original_signal_ms'),
			'available_ms', b.signal_ms,
			'entry_ms', JSON_EXTRACT(b.detail, '$.entry_ms'),
			'outcome_known_ms', JSON_EXTRACT(b.detail, '$.outcome_known_ms'),
			'exits', JSON_EXTRACT(b.detail, '$.exits'),
			'first_signal_id', JSON_EXTRACT(b.detail, '$.first_signal_id'),
			'direction_conflict', JSON_EXTRACT(b.detail, '$.direction_conflict')))
			FROM gp_data g
			LEFT JOIN ml_backtest_signals b ON b.run_id = ? AND b.signal_id = g.id`
		args = append(args, result.BacktestRun)
	} else {
		query += " FROM gp_data g"
	}
	query += " WHERE g.date BETWEEN ? AND ? ORDER BY g.date DESC, g.datetime DESC, g.id DESC"
	args = append(args, result.StartDate, result.EndDate)
	if result.Page == 0 {
		result.Page = 1
		result.PageSize = result.Total
	} else {
		lastPage := max(1, 1+(result.Total-1)/result.PageSize)
		result.Page = min(result.Page, lastPage)
		query += " LIMIT ? OFFSET ?"
		args = append(args, result.PageSize, (result.Page-1)*result.PageSize)
	}
	rows, err := tx.QueryContext(ctx, query, args...)
	if err != nil {
		return result, err
	}
	defer rows.Close()

	for rows.Next() {
		var row signalRow
		var raw []byte
		fields := []any{&row.ID, &row.Date, &row.DateTime, &row.MessageID, &raw, &row.Name,
			&row.SequenceScore, &row.TechnicalScore, &row.AIScore, &row.IsFail, &row.TP1, &row.TP2,
			&row.TP3, &row.Stop, &row.Entry, &row.IsTP1, &row.IsTP2, &row.IsTP3, &row.IsCancel}
		var backtest []byte
		if result.BacktestRun != "" {
			fields = append(fields, &backtest)
		}
		if err := rows.Scan(fields...); err != nil {
			return result, err
		}
		row.Messages = raw
		row.Backtest = backtest
		result.Items = append(result.Items, row)
	}
	if err := rows.Err(); err != nil {
		return result, err
	}
	return result, tx.Commit()
}
