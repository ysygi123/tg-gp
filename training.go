package main

import (
	"bytes"
	"context"
	"crypto/sha256"
	"database/sql"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"regexp"
	"strconv"

	"github.com/go-sql-driver/mysql"
)

var trainingRunID = regexp.MustCompile(`^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$`)

const backtestMarketUnavailable = "market_unavailable"

const backtestStopHitSQL = `COALESCE(
	JSON_UNQUOTE(JSON_EXTRACT(b.detail, '$.stop_hit')) = 'true',
	JSON_SEARCH(b.detail, 'one', 'stop', NULL, '$.exits[*].event') IS NOT NULL
)`

func (app *application) registerTrainingRoutes(mux *http.ServeMux) {
	mux.HandleFunc("GET /api/ml/cache/{series}/{symbol}/{start}", app.trainingCache)
	mux.HandleFunc("PUT /api/ml/cache/{series}/{symbol}/{start}", app.trainingCache)
	mux.HandleFunc("PUT /api/ml/runs/{run}", app.saveTrainingRun)
	mux.HandleFunc("GET /api/ml/runs/{run}", app.getTrainingRun)
	mux.HandleFunc("PUT /api/ml/runs/{run}/stops", app.syncTrainingStops)
	mux.HandleFunc("GET /api/ml/runs/{run}/models/{variant}", app.getTrainingModel)
}

func (app *application) trainingCache(w http.ResponseWriter, r *http.Request) {
	series, symbol := r.PathValue("series"), r.PathValue("symbol")
	start, err := strconv.ParseInt(r.PathValue("start"), 10, 64)
	switch series {
	case "kline-1m", "kline-5m", "kline-1h", "ratios-5m":
	default:
		writeError(w, http.StatusBadRequest, "未知的行情缓存序列")
		return
	}
	if err != nil || start < 0 || len([]rune(symbol)) > 64 || !marketSymbol.MatchString(symbol) {
		writeError(w, http.StatusBadRequest, "无效的行情缓存键")
		return
	}
	if r.Method == http.MethodGet {
		var payload []byte
		err := app.db.QueryRowContext(r.Context(), `SELECT payload FROM ml_market_cache
			WHERE series = ? AND symbol = ? AND start_ms = ?`, series, symbol, start).Scan(&payload)
		writeTrainingBlob(w, payload, err)
		return
	}
	payload, err := io.ReadAll(http.MaxBytesReader(w, r.Body, 1<<20))
	if err != nil {
		writeTrainingBodyError(w, err)
		return
	}
	if len(payload) < 2 || payload[0] != 0x1f || payload[1] != 0x8b {
		writeError(w, http.StatusBadRequest, "行情缓存需要 gzip 数据")
		return
	}
	_, err = app.db.ExecContext(r.Context(), `INSERT INTO ml_market_cache (series, symbol, start_ms, payload)
		VALUES (?, ?, ?, ?) ON DUPLICATE KEY UPDATE payload = ml_market_cache.payload`, series, symbol, start, payload)
	if err != nil {
		serverError(w, err)
		return
	}
	w.WriteHeader(http.StatusNoContent)
}

type trainingSignalResult struct {
	SignalID  int             `json:"signal_id"`
	SignalMS  int64           `json:"signal_ms"`
	Symbol    string          `json:"symbol"`
	Status    string          `json:"status"`
	NetReturn *float64        `json:"net_return"`
	Detail    json.RawMessage `json:"detail"`
}

type trainingRun struct {
	Settings      json.RawMessage        `json:"settings"`
	Report        json.RawMessage        `json:"report"`
	Models        map[string][]byte      `json:"models"`
	Signals       []trainingSignalResult `json:"signals"`
	BaseRunID     string                 `json:"base_run_id"`
	RequireLatest bool                   `json:"require_latest"`
}

func validTrainingVariant(value string) bool {
	return value == "klines" || value == "positioning" || value == "channel" || value == "grouped"
}

func (app *application) saveTrainingRun(w http.ResponseWriter, r *http.Request) {
	id := r.PathValue("run")
	if !trainingRunID.MatchString(id) {
		writeError(w, http.StatusBadRequest, "无效的回测批次 ID")
		return
	}
	body, err := io.ReadAll(http.MaxBytesReader(w, r.Body, 32<<20))
	if err != nil {
		writeTrainingBodyError(w, err)
		return
	}
	var run trainingRun
	if err := json.Unmarshal(body, &run); err != nil || len(run.Settings) == 0 || len(run.Report) == 0 ||
		len(run.Signals) == 0 {
		writeError(w, http.StatusBadRequest, "回测批次需要配置、报告和逐单明细")
		return
	}
	if run.BaseRunID == "" && (len(run.Models) == 0 || run.RequireLatest) ||
		run.BaseRunID != "" && (!trainingRunID.MatchString(run.BaseRunID) || run.BaseRunID == id || len(run.Models) != 0) {
		writeError(w, http.StatusBadRequest, "请提交训练模型或指定已有的来源批次")
		return
	}
	for variant, artifact := range run.Models {
		if !validTrainingVariant(variant) || len(artifact) == 0 || len(artifact) > 8<<20 {
			writeError(w, http.StatusBadRequest, "无效的训练模型")
			return
		}
	}
	seen := make(map[int]bool, len(run.Signals))
	for _, row := range run.Signals {
		if row.SignalID <= 0 || seen[row.SignalID] || row.SignalMS < 0 || len([]rune(row.Symbol)) > 64 ||
			len(row.Status) == 0 || len(row.Status) > 32 || len(row.Detail) == 0 {
			writeError(w, http.StatusBadRequest, "无效或重复的回测明细")
			return
		}
		seen[row.SignalID] = true
	}

	ctx := r.Context()
	var options *sql.TxOptions
	if run.RequireLatest {
		options = &sql.TxOptions{Isolation: sql.LevelSerializable}
	}
	tx, err := app.db.BeginTx(ctx, options)
	if err != nil {
		serverError(w, err)
		return
	}
	defer tx.Rollback()

	var latest string
	if run.RequireLatest {
		latest, err = resolveBacktestRun(ctx, tx, "")
		if err != nil {
			serverError(w, err)
			return
		}
	}
	digest := sha256.Sum256(body)
	result, err := tx.ExecContext(ctx, `INSERT INTO ml_backtest_runs (id, payload_sha256, settings, report)
		VALUES (?, ?, ?, ?) ON DUPLICATE KEY UPDATE id = ml_backtest_runs.id`, id, digest[:], run.Settings, run.Report)
	if err != nil {
		serverError(w, err)
		return
	}
	added, err := result.RowsAffected()
	if err != nil {
		serverError(w, err)
		return
	}
	response := trainingRunWriteResult{ID: id}
	var original []byte
	err = tx.QueryRowContext(ctx, "SELECT payload_sha256, FLOOR(UNIX_TIMESTAMP(created_at)) FROM ml_backtest_runs WHERE id = ?", id).
		Scan(&original, &response.CreatedAt)
	if err != nil {
		serverError(w, err)
		return
	}
	if added == 0 {
		if !bytes.Equal(original, digest[:]) {
			writeError(w, http.StatusConflict, "回测批次 ID 已用于其他结果")
			return
		}
		writeJSON(w, http.StatusOK, response)
		return
	}
	if run.BaseRunID != "" {
		if latest != run.BaseRunID && run.RequireLatest {
			writeError(w, http.StatusConflict, "已有更新的回测批次，请基于最新批次重新回放")
			return
		}
		copied, err := tx.ExecContext(ctx, `INSERT INTO ml_models (run_id, variant, artifact)
			SELECT ?, variant, artifact FROM ml_models WHERE run_id = ?`, id, run.BaseRunID)
		if err != nil {
			serverError(w, err)
			return
		}
		count, err := copied.RowsAffected()
		if err != nil {
			serverError(w, err)
			return
		}
		if count == 0 {
			writeError(w, http.StatusNotFound, "来源批次不存在或没有模型")
			return
		}
	}
	for variant, artifact := range run.Models {
		if _, err := tx.ExecContext(ctx, "INSERT INTO ml_models (run_id, variant, artifact) VALUES (?, ?, ?)",
			id, variant, artifact); err != nil {
			serverError(w, err)
			return
		}
	}
	insert, err := tx.PrepareContext(ctx, `INSERT INTO ml_backtest_signals
		(run_id, signal_id, signal_ms, symbol, status, net_return, detail) VALUES (?, ?, ?, ?, ?, ?, ?)`)
	if err != nil {
		serverError(w, err)
		return
	}
	defer insert.Close()
	for _, row := range run.Signals {
		if _, err := insert.ExecContext(ctx, id, row.SignalID, row.SignalMS, row.Symbol,
			row.Status, row.NetReturn, row.Detail); err != nil {
			serverError(w, err)
			return
		}
	}
	response.StopLossUpdated, err = updateBacktestStops(ctx, tx, id)
	if err != nil {
		serverError(w, err)
		return
	}
	if run.BaseRunID != "" {
		// Keep untouched rows and let the unique key reject replacements of other statuses.
		_, err = tx.ExecContext(ctx, `INSERT INTO ml_backtest_signals
			(run_id, signal_id, signal_ms, symbol, status, net_return, detail)
			SELECT ?, prior.signal_id, prior.signal_ms, prior.symbol, prior.status, prior.net_return, prior.detail
			FROM ml_backtest_signals prior
			LEFT JOIN ml_backtest_signals replayed ON replayed.run_id = ? AND replayed.signal_id = prior.signal_id
			WHERE prior.run_id = ? AND (prior.status <> ? OR replayed.signal_id IS NULL)`,
			id, id, run.BaseRunID, backtestMarketUnavailable)
		if err != nil {
			var duplicate *mysql.MySQLError
			if errors.As(err, &duplicate) && duplicate.Number == 1062 {
				writeError(w, http.StatusConflict, "回放策略已存在于来源批次")
				return
			}
			serverError(w, err)
			return
		}
	}
	if err := tx.Commit(); err != nil {
		serverError(w, err)
		return
	}
	writeJSON(w, http.StatusCreated, response)
}

type trainingRunWriteResult struct {
	ID              string `json:"id"`
	StopLossUpdated int64  `json:"stop_loss_updated"`
	CreatedAt       int64  `json:"created_at,omitempty"`
}

func updateBacktestStops(ctx context.Context, db interface {
	ExecContext(context.Context, string, ...any) (sql.Result, error)
}, id string) (int64, error) {
	// Match the replayed price levels so stale results for changed prices are skipped.
	result, err := db.ExecContext(ctx, `
		UPDATE ml_backtest_signals b
		JOIN gp_data g ON g.id = b.signal_id AND UPPER(g.gp_name) = b.symbol
		SET g.is_fail = 1
		WHERE b.run_id = ? AND b.status = 'settled'
			AND COALESCE(g.is_fail, 0) = 0
			AND `+backtestStopHitSQL+`
			AND g.rc = CAST(b.detail->>'$.limit' AS DECIMAL(21,8))
			AND g.zs = CAST(b.detail->>'$.stop' AS DECIMAL(21,8))
			AND g.tp1 = CAST(b.detail->>'$.targets[0]' AS DECIMAL(21,8))
			AND g.tp2 = COALESCE(CAST(b.detail->>'$.targets[1]' AS DECIMAL(21,8)), 0)
			AND g.tp3 = COALESCE(CAST(b.detail->>'$.targets[2]' AS DECIMAL(21,8)), 0)`, id)
	if err != nil {
		return 0, err
	}
	return result.RowsAffected()
}

func (app *application) syncTrainingStops(w http.ResponseWriter, r *http.Request) {
	id := r.PathValue("run")
	if !trainingRunID.MatchString(id) {
		writeError(w, http.StatusBadRequest, "无效的回测批次 ID")
		return
	}
	ctx := r.Context()
	var exists int
	err := app.db.QueryRowContext(ctx, "SELECT 1 FROM ml_backtest_runs WHERE id = ?", id).Scan(&exists)
	if errors.Is(err, sql.ErrNoRows) {
		writeError(w, http.StatusNotFound, "没有该回测批次")
		return
	}
	if err != nil {
		serverError(w, err)
		return
	}
	updated, err := updateBacktestStops(ctx, app.db, id)
	if err != nil {
		serverError(w, err)
		return
	}
	writeJSON(w, http.StatusOK, trainingRunWriteResult{ID: id, StopLossUpdated: updated})
}

func (app *application) getTrainingRun(w http.ResponseWriter, r *http.Request) {
	var settings, report json.RawMessage
	var createdAt int64
	id := r.PathValue("run")
	err := app.db.QueryRowContext(r.Context(), "SELECT settings, report, FLOOR(UNIX_TIMESTAMP(created_at)) FROM ml_backtest_runs WHERE id = ?",
		id).Scan(&settings, &report, &createdAt)
	if errors.Is(err, sql.ErrNoRows) {
		writeError(w, http.StatusNotFound, "没有该回测批次")
		return
	}
	if err != nil {
		serverError(w, err)
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{"id": id, "created_at": createdAt, "settings": settings, "report": report})
}

func (app *application) getTrainingModel(w http.ResponseWriter, r *http.Request) {
	var artifact []byte
	err := app.db.QueryRowContext(r.Context(), "SELECT artifact FROM ml_models WHERE run_id = ? AND variant = ?",
		r.PathValue("run"), r.PathValue("variant")).Scan(&artifact)
	writeTrainingBlob(w, artifact, err)
}

func writeTrainingBlob(w http.ResponseWriter, data []byte, err error) {
	if errors.Is(err, sql.ErrNoRows) {
		writeError(w, http.StatusNotFound, "没有该记录")
		return
	}
	if err != nil {
		serverError(w, err)
		return
	}
	w.Header().Set("Content-Type", "application/octet-stream")
	w.Header().Set("Cache-Control", "no-store")
	_, _ = w.Write(data)
}

func writeTrainingBodyError(w http.ResponseWriter, err error) {
	var sizeError *http.MaxBytesError
	if errors.As(err, &sizeError) {
		writeError(w, http.StatusRequestEntityTooLarge, "训练数据超过接口限制")
		return
	}
	writeError(w, http.StatusBadRequest, "无法读取训练数据")
}
