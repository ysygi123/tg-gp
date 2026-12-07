package main

import (
	"context"
	"database/sql"
	"database/sql/driver"
	"errors"
	"fmt"
	"log"
	"net/http"
	"time"
)

const maxExportBytes = 64 << 20

var errImportBusy = errors.New("已有导入正在运行，请稍后重试")

type importResult struct {
	Total            int `json:"total_messages"`
	Inserted         int `json:"inserted"`
	Updated          int `json:"updated"`
	Unchanged        int `json:"unchanged"`
	RepliesMatched   int `json:"replies_matched"`
	RepliesUnmatched int `json:"replies_unmatched"`
	OutcomesUpdated  int `json:"outcomes_updated"`
	Skipped          int `json:"skipped"`
}

type storedSignal struct {
	id      int64
	targets outcome
}

func (app *application) importExport(w http.ResponseWriter, r *http.Request) {
	r.Body = http.MaxBytesReader(w, r.Body, maxExportBytes)
	defer r.Body.Close()

	batch, err := readExport(r.Body, app.location)
	if err != nil {
		var sizeErr *http.MaxBytesError
		if errors.As(err, &sizeErr) {
			writeError(w, http.StatusRequestEntityTooLarge, "JSON 文件不能超过 64 MiB")
			return
		}
		writeError(w, http.StatusBadRequest, err.Error())
		return
	}

	ctx, cancel := context.WithTimeout(r.Context(), 90*time.Second)
	defer cancel()
	result, err := app.saveExport(ctx, batch)
	if err != nil {
		if errors.Is(err, errImportBusy) {
			writeError(w, http.StatusConflict, err.Error())
			return
		}
		serverError(w, err)
		return
	}
	writeJSON(w, http.StatusOK, result)
}

func (app *application) saveExport(ctx context.Context, batch importBatch) (importResult, error) {
	result := importResult{Total: batch.total, Skipped: batch.total - len(batch.signals) - len(batch.replies)}
	if len(batch.signals) == 0 && len(batch.replies) == 0 {
		return result, nil
	}

	conn, err := app.db.Conn(ctx)
	if err != nil {
		return result, err
	}
	defer conn.Close()

	// The existing table permits duplicate message IDs. Serialize imports across
	// server processes while leaving existing rows and the table key intact.
	const lockName = "CONCAT('tg-gp/import/', MD5(DATABASE()))"
	var locked int
	err = conn.QueryRowContext(ctx, "SELECT GET_LOCK("+lockName+", 5)").Scan(&locked)
	if err != nil {
		_ = conn.Raw(func(any) error { return driver.ErrBadConn })
		return result, err
	}
	if locked != 1 {
		return result, errImportBusy
	}
	defer func() {
		unlockCtx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
		defer cancel()
		if _, err := conn.ExecContext(unlockCtx, "DO RELEASE_LOCK("+lockName+")"); err != nil {
			log.Printf("释放导入锁：%v", err)
			_ = conn.Raw(func(any) error { return driver.ErrBadConn })
		}
	}()

	tx, err := conn.BeginTx(ctx, nil)
	if err != nil {
		return result, err
	}
	defer tx.Rollback()

	records, err := loadStoredSignals(ctx, tx)
	if err != nil {
		return result, err
	}
	if err := saveOriginals(ctx, tx, batch.signals, records, &result); err != nil {
		return result, err
	}
	if err := saveReplies(ctx, tx, batch.replies, records, &result); err != nil {
		return result, err
	}
	return result, tx.Commit()
}

func loadStoredSignals(ctx context.Context, tx *sql.Tx) (map[int][]storedSignal, error) {
	rows, err := tx.QueryContext(ctx, `
		SELECT id, messsage_id, tp1 <> 0, tp2 <> 0, tp3 <> 0
		FROM gp_data WHERE messsage_id > 0`)
	if err != nil {
		return nil, err
	}
	defer rows.Close()

	records := make(map[int][]storedSignal)
	for rows.Next() {
		var row storedSignal
		var messageID int
		var configured [3]bool
		if err := rows.Scan(&row.id, &messageID, &configured[0], &configured[1], &configured[2]); err != nil {
			return nil, err
		}
		for index, present := range configured {
			if present {
				row.targets |= hitTP1 << index
			}
		}
		records[messageID] = append(records[messageID], row)
	}
	return records, rows.Err()
}

func saveOriginals(ctx context.Context, tx *sql.Tx, signals []signal, records map[int][]storedSignal, result *importResult) error {
	if len(signals) == 0 {
		return nil
	}
	insert, err := tx.PrepareContext(ctx, `
		INSERT INTO gp_data (date, datetime, messages, gp_name, xuliezhuangtai_score, jishupingji_score,
		                    tp1, tp2, tp3, zs, rc, messsage_id)
		VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`)
	if err != nil {
		return err
	}
	defer insert.Close()
	update, err := tx.PrepareContext(ctx, `
		UPDATE gp_data SET date = ?, datetime = ?, messages = ?, gp_name = ?,
		       xuliezhuangtai_score = ?, jishupingji_score = ?, tp1 = ?, tp2 = ?, tp3 = ?, zs = ?, rc = ?
		WHERE id = ?`)
	if err != nil {
		return err
	}
	defer update.Close()

	for _, record := range signals {
		args := []any{
			record.date.Format(dayFormat), record.date.Format("2006-01-02 15:04:05"), string(record.raw),
			record.name, record.sequence, record.technical, record.tp[0], record.tp[1], record.tp[2],
			record.stop, record.entry,
		}

		existing := records[record.id]
		if len(existing) == 0 {
			change, err := insert.ExecContext(ctx, append(args, record.id)...)
			if err != nil {
				return fmt.Errorf("插入原始消息 %d：%w", record.id, err)
			}
			id, err := change.LastInsertId()
			if err != nil {
				return err
			}
			records[record.id] = []storedSignal{{id: id, targets: record.targets}}
			result.Inserted++
			continue
		}

		var updated int64
		for i := range existing {
			change, err := update.ExecContext(ctx, append(args, existing[i].id)...)
			if err != nil {
				return fmt.Errorf("更新原始消息 %d：%w", record.id, err)
			}
			count, err := change.RowsAffected()
			if err != nil {
				return err
			}
			updated += count
			existing[i].targets = record.targets
		}
		if updated > 0 {
			result.Updated++
		} else {
			result.Unchanged++
		}
	}
	return nil
}

func saveReplies(ctx context.Context, tx *sql.Tx, replies []reply, records map[int][]storedSignal, result *importResult) error {
	updates := make(map[int64]outcome)
	for _, reply := range replies {
		originals := records[reply.parentID]
		if len(originals) == 0 {
			result.RepliesUnmatched++
			continue
		}
		result.RepliesMatched++
		for _, original := range originals {
			status := reply.status
			if status == allTargets {
				status = original.targets
			}
			updates[original.id] |= status
		}
	}
	if len(updates) == 0 {
		return nil
	}

	update, err := tx.PrepareContext(ctx, `
		UPDATE gp_data SET is_tp1 = IF(?, 1, is_tp1), is_tp2 = IF(?, 1, is_tp2),
		       is_tp3 = IF(?, 1, is_tp3), is_fail = IF(?, 1, is_fail), is_cancle = IF(?, 1, is_cancle)
		WHERE id = ?`)
	if err != nil {
		return err
	}
	defer update.Close()
	for id, status := range updates {
		change, err := update.ExecContext(ctx, status&hitTP1 != 0, status&hitTP2 != 0,
			status&hitTP3 != 0, status&hitStop != 0, status&cancelled != 0, id)
		if err != nil {
			return fmt.Errorf("更新策略 %d 的回复状态：%w", id, err)
		}
		count, err := change.RowsAffected()
		if err != nil {
			return err
		}
		result.OutcomesUpdated += int(count)
	}
	return nil
}
