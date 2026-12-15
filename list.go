package main

import (
	"context"
	"database/sql"
	"encoding/json"
	"errors"
	"net/http"
	"net/url"
	"strconv"
	"strings"
	"time"

	"github.com/go-sql-driver/mysql"
)

const dayFormat = "2006-01-02"

var errBacktestNotFound = errors.New("回测批次不存在")

type signalRow struct {
	ID             int             `json:"id"`
	Date           string          `json:"date"`
	DateTime       *string         `json:"datetime"`
	MessageID      int             `json:"messsage_id"`
	Messages       json.RawMessage `json:"messages"`
	RulePass       *passCount      `json:"channel_rule_pass"`
	ModelPass      *passCount      `json:"channel_model_pass"`
	Name           string          `json:"gp_name"`
	StrategyType   *string         `json:"strategy_type"`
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
	HistoryStats   *outcomeCounts  `json:"symbol_history_stats,omitempty"`
}

func (row *signalRow) setMessageFields(raw json.RawMessage, targetCount int) {
	row.Messages = raw
	text, _ := telegramMessageText(raw)
	row.RulePass, row.ModelPass = passCountsFromText(text)
	if strategyType := strategyFromText(text, targetCount); strategyType != "" {
		row.StrategyType = &strategyType
	}
}

type signalScope struct {
	Today       string `json:"today"`
	StartDate   string `json:"start_date"`
	EndDate     string `json:"end_date"`
	AllDates    bool   `json:"all_dates,omitempty"`
	Symbol      string `json:"symbol,omitempty"`
	SymbolExact bool   `json:"symbol_exact,omitempty"`
}

type signalPage struct {
	signalScope
	BacktestRun      string          `json:"backtest_run_id,omitempty"`
	Unbacktested     bool            `json:"unbacktested,omitempty"`
	BacktestStopLoss *int            `json:"backtest_stop_loss,omitempty"`
	Page             int             `json:"page"`
	PageSize         int             `json:"page_size"`
	Total            int             `json:"total"`
	TakeProfit       int             `json:"take_profit"`
	StopLoss         int             `json:"stop_loss"`
	SymbolStats      []symbolStats   `json:"symbol_stats,omitempty"`
	DirectionStats   *directionStats `json:"direction_stats,omitempty"`
	Summary          *signalSummary  `json:"summary,omitempty"`
	Items            []signalRow     `json:"items"`
}

type symbolStats struct {
	Name string `json:"gp_name"`
	outcomeCounts
}

type outcomeCounts struct {
	SignalCount  int `json:"signal_count"`
	TP1Count     int `json:"tp1_count"`
	TP1Hits      int `json:"tp1_hits"`
	TP2Count     int `json:"tp2_count"`
	TP2Hits      int `json:"tp2_hits"`
	TP3Count     int `json:"tp3_count"`
	TP3Hits      int `json:"tp3_hits"`
	StopLossHits int `json:"stop_loss_hits"`
}

type directionStats struct {
	Long         outcomeCounts `json:"long"`
	Short        outcomeCounts `json:"short"`
	UnknownCount int           `json:"unknown_count"`
}

func dateBounds(query url.Values, today string) (string, string, error) {
	day := query.Get("date")
	start := query.Get("start_date")
	end := query.Get("end_date")
	switch {
	case query.Get("all_dates") != "":
		if query.Get("all_dates") != "1" || day != "" || start != "" || end != "" {
			return "", "", errors.New("查询全部日期请使用 all_dates=1，且不填写日期")
		}
		return "", "", nil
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

func (app *application) signalScope(query url.Values) (signalScope, error) {
	today := time.Now().In(app.location).Format(dayFormat)
	start, end, err := dateBounds(query, today)
	if err != nil {
		return signalScope{}, err
	}
	symbol := strings.TrimSuffix(strings.ToUpper(strings.TrimSpace(query.Get("symbol"))), ".P")
	exact := query.Get("symbol_exact")
	if exact != "" && (exact != "1" || symbol == "") {
		return signalScope{}, errors.New("精确查询请使用 symbol_exact=1 并填写标的名称")
	}
	return signalScope{
		Today: today, StartDate: start, EndDate: end, AllDates: start == "",
		Symbol: symbol, SymbolExact: exact == "1",
	}, nil
}

func (scope signalScope) sqlFilter() (string, []any) {
	where := " WHERE 1 = 1"
	var args []any
	if !scope.AllDates {
		where += " AND g.date BETWEEN ? AND ?"
		args = append(args, scope.StartDate, scope.EndDate)
	}
	if scope.SymbolExact {
		where += " AND UPPER(g.gp_name) IN (?, ?)"
		args = append(args, scope.Symbol, scope.Symbol+".P")
	} else if scope.Symbol != "" {
		where += " AND LOCATE(?, UPPER(g.gp_name)) > 0"
		args = append(args, scope.Symbol)
	}
	return where, args
}

func symbolStatsOrderBy(query url.Values) (string, error) {
	direction := query.Get("sort_order")
	var hits, count string
	switch query.Get("sort_by") {
	case "":
		if direction != "" {
			return "", errors.New("指定 sort_order 时需要填写 sort_by")
		}
		return "totals.gp_name", nil
	case "tp1":
		hits, count = "tp1_hits", "tp1_count"
	case "tp2":
		hits, count = "tp2_hits", "tp2_count"
	case "tp3":
		hits, count = "tp3_hits", "tp3_count"
	case "stop_loss":
		hits, count = "stop_loss_hits", "signal_count"
	default:
		return "", errors.New("sort_by 必须为 tp1、tp2、tp3 或 stop_loss")
	}
	switch direction {
	case "", "desc":
		direction = "DESC"
	case "asc":
		direction = "ASC"
	default:
		return "", errors.New("sort_order 必须为 asc 或 desc")
	}
	hits, count = "totals."+hits, "totals."+count
	return count + " = 0, CAST(" + hits + " AS DECIMAL(40,20)) / NULLIF(" + count + ", 0) " + direction + ", totals.gp_name", nil
}

func (app *application) listSignals(w http.ResponseWriter, r *http.Request) {
	query := r.URL.Query()
	backtestRun := query.Get("backtest_run_id")
	if backtestRun != "" && !trainingRunID.MatchString(backtestRun) {
		writeError(w, http.StatusBadRequest, "无效的回测批次 ID")
		return
	}
	unbacktested := query.Get("unbacktested")
	if unbacktested != "" && unbacktested != "1" {
		writeError(w, http.StatusBadRequest, "仅查询待回放策略请使用 unbacktested=1")
		return
	}
	summary := query.Get("summary")
	if summary != "" && summary != "1" {
		writeError(w, http.StatusBadRequest, "查询策略统计请使用 summary=1")
		return
	}
	scope, err := app.signalScope(query)
	if err != nil {
		writeError(w, http.StatusBadRequest, err.Error())
		return
	}
	statsOrder, err := symbolStatsOrderBy(query)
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
		signalScope: scope, Page: page, PageSize: pageSize,
		BacktestRun: backtestRun, Unbacktested: unbacktested == "1", Items: []signalRow{},
	}, statsOrder, summary == "1")
	if err != nil {
		if errors.Is(err, errBacktestNotFound) {
			writeError(w, http.StatusNotFound, err.Error())
			return
		}
		serverError(w, err)
		return
	}
	writeJSON(w, http.StatusOK, result)
}

func (app *application) listSymbolStats(w http.ResponseWriter, r *http.Request) {
	query := r.URL.Query()
	scope, err := app.signalScope(query)
	if err != nil {
		writeError(w, http.StatusBadRequest, err.Error())
		return
	}
	statsOrder, err := symbolStatsOrderBy(query)
	if err != nil {
		writeError(w, http.StatusBadRequest, err.Error())
		return
	}
	where, args := scope.sqlFilter()
	stats, err := querySymbolStats(r.Context(), app.db, where, args, statsOrder)
	if err != nil {
		serverError(w, err)
		return
	}
	writeJSON(w, http.StatusOK, struct {
		signalScope
		Items []symbolStats `json:"items"`
	}{scope, stats})
}

func resolveBacktestRun(ctx context.Context, tx *sql.Tx, requested string) (string, error) {
	query := "SELECT id FROM ml_backtest_runs ORDER BY created_at DESC, id DESC LIMIT 1"
	var args []any
	if requested != "" {
		query = "SELECT id FROM ml_backtest_runs WHERE id = ?"
		args = append(args, requested)
	}
	var id string
	err := tx.QueryRowContext(ctx, query, args...).Scan(&id)
	var databaseError *mysql.MySQLError
	if errors.Is(err, sql.ErrNoRows) || (errors.As(err, &databaseError) && databaseError.Number == 1146) {
		if requested != "" {
			return "", errBacktestNotFound
		}
		return "", nil
	}
	return id, err
}

func (app *application) querySignals(r *http.Request, result signalPage, statsOrder string, includeSummary bool) (signalPage, error) {
	ctx := r.Context()
	tx, err := app.db.BeginTx(ctx, &sql.TxOptions{ReadOnly: true, Isolation: sql.LevelRepeatableRead})
	if err != nil {
		return result, err
	}
	defer tx.Rollback()

	where, filterArgs := result.sqlFilter()
	if result.Unbacktested {
		result.BacktestRun, err = resolveBacktestRun(ctx, tx, result.BacktestRun)
		if err != nil {
			return result, err
		}
		if result.BacktestRun != "" {
			where += ` AND NOT EXISTS (
				SELECT 1 FROM ml_backtest_signals covered WHERE covered.run_id = ? AND covered.signal_id = g.id
					AND covered.status <> ?
			)`
			filterArgs = append(filterArgs, result.BacktestRun, backtestMarketUnavailable)
			count := 0
			result.BacktestStopLoss = &count
		}
	}

	err = tx.QueryRowContext(ctx, `
		SELECT COUNT(*),
		       COUNT(CASE WHEN is_tp1 = 1 OR is_tp2 = 1 OR is_tp3 = 1 THEN 1 END),
		       COUNT(CASE WHEN is_fail = 1 THEN 1 END)
		FROM gp_data g`+where, filterArgs...).
		Scan(&result.Total, &result.TakeProfit, &result.StopLoss)
	if err != nil {
		return result, err
	}

	includeBacktest := result.BacktestRun != ""
	if includeBacktest && !result.Unbacktested {
		var count int
		err := tx.QueryRowContext(ctx, `
			SELECT COUNT(*) FROM ml_backtest_signals b
			JOIN gp_data g ON g.id = b.signal_id AND b.run_id = ?`+where+`
			AND b.status = 'settled' AND `+backtestStopHitSQL,
			append([]any{result.BacktestRun}, filterArgs...)...).Scan(&count)
		if err != nil {
			return result, err
		}
		result.BacktestStopLoss = &count
	}
	if result.Symbol != "" {
		result.SymbolStats, err = querySymbolStats(ctx, tx, where, filterArgs, statsOrder)
		if err != nil {
			return result, err
		}
	}
	if result.SymbolExact {
		result.DirectionStats, err = queryDirectionStats(ctx, tx, where, filterArgs)
		if err != nil {
			return result, err
		}
	}
	if includeSummary {
		result.Summary, err = querySignalSummary(ctx, tx, where, filterArgs)
		if err != nil {
			return result, err
		}
	}

	query := `
		SELECT g.id, g.date, g.datetime, g.messsage_id, g.messages, g.gp_name,
		       g.xuliezhuangtai_score, g.jishupingji_score, g.ai_score,
		       g.is_fail, g.tp1, g.tp2, g.tp3, g.zs, g.rc, g.is_tp1, g.is_tp2, g.is_tp3, g.is_cancle,
		       ` + targetCountSQL
	var args []any
	if includeBacktest {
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
			'grouped_stats', JSON_EXTRACT(b.detail, '$.grouped_stats'),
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
	query += where + " ORDER BY g.date DESC, g.datetime DESC, g.id DESC"
	args = append(args, filterArgs...)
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
		var targetCount int
		fields := []any{&row.ID, &row.Date, &row.DateTime, &row.MessageID, &raw, &row.Name,
			&row.SequenceScore, &row.TechnicalScore, &row.AIScore, &row.IsFail, &row.TP1, &row.TP2,
			&row.TP3, &row.Stop, &row.Entry, &row.IsTP1, &row.IsTP2, &row.IsTP3, &row.IsCancel, &targetCount}
		var backtest []byte
		if includeBacktest {
			fields = append(fields, &backtest)
		}
		if err := rows.Scan(fields...); err != nil {
			return result, err
		}
		row.setMessageFields(raw, targetCount)
		row.Backtest = backtest
		result.Items = append(result.Items, row)
	}
	if err := rows.Err(); err != nil {
		return result, err
	}
	if len(result.Items) > 0 {
		stats := result.SymbolStats
		if !result.AllDates || result.Symbol == "" || result.Unbacktested {
			stats, err = queryPageSymbolStats(ctx, tx, result.Items)
			if err != nil {
				return result, err
			}
		}
		byName := make(map[string]*outcomeCounts, len(stats))
		for i := range stats {
			byName[strings.ToUpper(stats[i].Name)] = &stats[i].outcomeCounts
		}
		for i := range result.Items {
			item := &result.Items[i]
			item.HistoryStats = byName[strings.ToUpper(item.Name)]
		}
	}
	return result, tx.Commit()
}

func queryPageSymbolStats(ctx context.Context, tx *sql.Tx, items []signalRow) ([]symbolStats, error) {
	seen := make(map[string]bool)
	names := make([]string, 0)
	for _, item := range items {
		name := strings.ToUpper(item.Name)
		if !seen[name] {
			seen[name] = true
			names = append(names, name)
		}
	}
	encoded, err := json.Marshal(names)
	if err != nil {
		return nil, err
	}
	return querySymbolStats(ctx, tx, ` WHERE UPPER(g.gp_name) IN (
		SELECT names.symbol FROM JSON_TABLE(?, '$[*]' COLUMNS (symbol VARCHAR(255) PATH '$')) names
	)`, []any{string(encoded)}, "totals.gp_name")
}

type symbolStatsQuerier interface {
	QueryContext(context.Context, string, ...any) (*sql.Rows, error)
}

const targetCountSQL = `IF(g.tp1 <> 0, 1, 0) + IF(g.tp2 <> 0, 1, 0) + IF(g.tp3 <> 0, 1, 0)`

const outcomeFlags = `
	IF(is_cancle = 0, 1, 0) AS included,
	IF(is_cancle = 0 AND tp1 <> 0, 1, 0) AS has_tp1,
	IF(is_cancle = 0 AND tp1 <> 0 AND is_tp1 = 1, 1, 0) AS hit_tp1,
	IF(is_cancle = 0 AND tp2 <> 0, 1, 0) AS has_tp2,
	IF(is_cancle = 0 AND tp2 <> 0 AND is_tp2 = 1, 1, 0) AS hit_tp2,
	IF(is_cancle = 0 AND tp3 <> 0, 1, 0) AS has_tp3,
	IF(is_cancle = 0 AND tp3 <> 0 AND is_tp3 = 1, 1, 0) AS hit_tp3,
	IF(is_cancle = 0 AND is_fail = 1, 1, 0) AS hit_stop_loss`

func (counts *outcomeCounts) scanFields() []any {
	return []any{&counts.SignalCount, &counts.TP1Count, &counts.TP1Hits, &counts.TP2Count, &counts.TP2Hits,
		&counts.TP3Count, &counts.TP3Hits, &counts.StopLossHits}
}

func (counts *outcomeCounts) add(item outcomeCounts) {
	counts.SignalCount += item.SignalCount
	counts.TP1Count += item.TP1Count
	counts.TP1Hits += item.TP1Hits
	counts.TP2Count += item.TP2Count
	counts.TP2Hits += item.TP2Hits
	counts.TP3Count += item.TP3Count
	counts.TP3Hits += item.TP3Hits
	counts.StopLossHits += item.StopLossHits
}

func querySymbolStats(ctx context.Context, db symbolStatsQuerier, where string, args []any, orderBy string) ([]symbolStats, error) {
	rows, err := db.QueryContext(ctx, `
		SELECT totals.*
		FROM (
			SELECT flags.gp_name,
			       SUM(flags.included) AS signal_count,
			       SUM(flags.has_tp1) AS tp1_count, SUM(flags.hit_tp1) AS tp1_hits,
			       SUM(flags.has_tp2) AS tp2_count, SUM(flags.hit_tp2) AS tp2_hits,
			       SUM(flags.has_tp3) AS tp3_count, SUM(flags.hit_tp3) AS tp3_hits,
			       SUM(flags.hit_stop_loss) AS stop_loss_hits
			FROM (SELECT g.gp_name, `+outcomeFlags+` FROM gp_data g`+where+`) flags
			GROUP BY flags.gp_name
		) totals
		ORDER BY `+orderBy, args...)
	if err != nil {
		return nil, err
	}
	defer rows.Close()

	stats := []symbolStats{}
	for rows.Next() {
		var item symbolStats
		if err := rows.Scan(append([]any{&item.Name}, item.scanFields()...)...); err != nil {
			return nil, err
		}
		stats = append(stats, item)
	}
	return stats, rows.Err()
}

func queryDirectionStats(ctx context.Context, tx *sql.Tx, where string, args []any) (*directionStats, error) {
	rows, err := tx.QueryContext(ctx, `SELECT g.messages, `+outcomeFlags+` FROM gp_data g`+where+` AND g.is_cancle = 0`, args...)
	if err != nil {
		return nil, err
	}
	defer rows.Close()

	stats := &directionStats{}
	for rows.Next() {
		var raw []byte
		var item outcomeCounts
		if err := rows.Scan(append([]any{&raw}, item.scanFields()...)...); err != nil {
			return nil, err
		}
		switch telegramDirection(raw) {
		case "long":
			stats.Long.add(item)
		case "short":
			stats.Short.add(item)
		default:
			stats.UnknownCount++
		}
	}
	return stats, rows.Err()
}
