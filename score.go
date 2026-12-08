package main

import (
	"context"
	"database/sql"
	"encoding/json"
	"errors"
	"io"
	"net/http"

	"github.com/go-sql-driver/mysql"
)

type aiScoreUpdate struct {
	ID    int32        `json:"id"`
	Score *json.Number `json:"ai_score"`
}

func (app *application) updateAIScore(w http.ResponseWriter, r *http.Request) {
	body := http.MaxBytesReader(w, r.Body, 4<<10)
	defer body.Close()
	decoder := json.NewDecoder(body)
	decoder.DisallowUnknownFields()

	var input aiScoreUpdate
	err := decoder.Decode(&input)
	if err == nil {
		err = decoder.Decode(new(json.RawMessage))
		if err == io.EOF {
			err = nil
		} else if err == nil {
			err = errors.New("请求体只能包含一个 JSON 对象")
		}
	}
	if err != nil {
		var sizeErr *http.MaxBytesError
		if errors.As(err, &sizeErr) {
			writeError(w, http.StatusRequestEntityTooLarge, "请求体不能超过 4 KiB")
		} else {
			writeError(w, http.StatusBadRequest, "请求体需要包含 id 和 ai_score 的 JSON 对象")
		}
		return
	}
	if input.ID <= 0 || input.Score == nil {
		writeError(w, http.StatusBadRequest, "id 必须是正整数，ai_score 必须是数值或十进制字符串")
		return
	}

	score, err := app.saveAIScore(r.Context(), input.ID, input.Score.String())
	if err != nil {
		var mysqlErr *mysql.MySQLError
		switch {
		case errors.Is(err, sql.ErrNoRows):
			writeError(w, http.StatusNotFound, "策略记录不存在")
		case errors.As(err, &mysqlErr) && (mysqlErr.Number == 1264 || mysqlErr.Number == 1292):
			writeError(w, http.StatusBadRequest, "ai_score 超出数据库字段允许的范围")
		default:
			serverError(w, err)
		}
		return
	}

	writeJSON(w, http.StatusOK, struct {
		ID    int32  `json:"id"`
		Score string `json:"ai_score"`
	}{input.ID, score})
}

func (app *application) saveAIScore(ctx context.Context, id int32, score string) (string, error) {
	tx, err := app.db.BeginTx(ctx, &sql.TxOptions{Isolation: sql.LevelRepeatableRead})
	if err != nil {
		return "", err
	}
	defer tx.Rollback()

	if _, err := tx.ExecContext(ctx, `UPDATE gp_data SET ai_score = ? WHERE id = ?`, score, id); err != nil {
		return "", err
	}
	var storedScore string
	if err := tx.QueryRowContext(ctx, `SELECT ai_score FROM gp_data WHERE id = ? FOR UPDATE`, id).Scan(&storedScore); err != nil {
		return "", err
	}
	return storedScore, tx.Commit()
}
