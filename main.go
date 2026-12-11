package main

import (
	"context"
	"database/sql"
	"embed"
	"encoding/json"
	"errors"
	"io/fs"
	"log"
	"net/http"
	"os"
	"time"
	_ "time/tzdata"

	"github.com/go-sql-driver/mysql"
)

//go:embed web
var webFiles embed.FS

const exportChannelID = 2888987782

type application struct {
	db       *sql.DB
	location *time.Location
	market   marketClient
}

func main() {
	if err := run(); err != nil {
		log.Fatal(err)
	}
}

func run() error {
	location, err := time.LoadLocation("Asia/Shanghai")
	if err != nil {
		return err
	}

	config := mysql.NewConfig()
	config.Net = "tcp"
	config.Addr = env("MYSQL_ADDR", "127.0.0.1:33306")
	config.User = env("MYSQL_USER", "root")
	config.Passwd = env("MYSQL_PASSWORD", "123456")
	config.DBName = env("MYSQL_DATABASE", "gp")
	config.Collation = "utf8mb4_general_ci"
	config.Timeout = 5 * time.Second
	config.Loc = location

	db, err := sql.Open("mysql", config.FormatDSN())
	if err != nil {
		return err
	}
	defer db.Close()
	db.SetMaxOpenConns(10)
	db.SetMaxIdleConns(5)
	db.SetConnMaxLifetime(5 * time.Minute)

	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	err = db.PingContext(ctx)
	cancel()
	if err != nil {
		return err
	}

	app := &application{
		db: db, location: location, market: newMarketClient(os.Getenv("BINANCE_API_KEY")),
	}
	server := &http.Server{
		Addr:              env("HTTP_ADDR", "127.0.0.1:8080"),
		Handler:           app.routes(),
		ReadHeaderTimeout: 5 * time.Second,
		ReadTimeout:       2 * time.Minute,
		WriteTimeout:      2 * time.Minute,
		IdleTimeout:       time.Minute,
	}

	log.Printf("策略台监听 %s", server.Addr)
	return server.ListenAndServe()
}

func (app *application) routes() http.Handler {
	assets, err := fs.Sub(webFiles, "web")
	if err != nil {
		panic(err)
	}
	mux := http.NewServeMux()
	mux.HandleFunc("GET /api/gp-data", app.listSignals)
	mux.HandleFunc("GET /api/gp-data/symbol-stats", app.listSymbolStats)
	mux.HandleFunc("GET /api/gp-data/win-rate-stats", app.listWinRateStats)
	mux.HandleFunc("POST /api/gp-data/ai-score", app.updateAIScore)
	mux.HandleFunc("GET /api/backtests", app.listBacktests)
	mux.HandleFunc("POST /api/import", app.importExport)
	mux.HandleFunc("GET /api/market/klines", app.market.klines)
	mux.HandleFunc("GET /api/market/top-long-short-account-ratio", app.market.ratios(binanceAccountRatioPath))
	mux.HandleFunc("GET /api/market/top-long-short-position-ratio", app.market.ratios(binancePositionRatioPath))
	app.registerTrainingRoutes(mux)
	mux.Handle("GET /", http.FileServerFS(assets))
	return mux
}

func env(key, fallback string) string {
	if value, ok := os.LookupEnv(key); ok {
		return value
	}
	return fallback
}

func writeJSON(w http.ResponseWriter, status int, value any) {
	w.Header().Set("Content-Type", "application/json; charset=utf-8")
	w.Header().Set("Cache-Control", "no-store")
	w.WriteHeader(status)
	if err := json.NewEncoder(w).Encode(value); err != nil {
		log.Printf("发送 JSON：%v", err)
	}
}

func writeError(w http.ResponseWriter, status int, message string) {
	writeJSON(w, status, map[string]string{"error": message})
}

func serverError(w http.ResponseWriter, err error) {
	if !errors.Is(err, context.Canceled) {
		log.Printf("数据库操作失败：%v", err)
	}
	writeError(w, http.StatusInternalServerError, "数据库操作失败，请查看服务日志。")
}
