package main

import (
	"context"
	"database/sql"
	"fmt"
	"log/slog"
	"net/http"
	"os"
	"os/signal"
	"syscall"
	"time"

	_ "github.com/lib/pq"
	"tbank-sre/taskboard/internal/logging"
	"tbank-sre/taskboard/internal/runtimedemo"
	"tbank-sre/taskboard/internal/taskboard"
)

func run() error {
	level := slog.LevelInfo
	if err := level.UnmarshalText([]byte(env("LOG_LEVEL", "INFO"))); err != nil {
		return fmt.Errorf("invalid LOG_LEVEL")
	}
	version := env("APP_VERSION", "dev")
	slog.SetDefault(logging.New(os.Stdout, level, env("SERVICE_NAME", "taskboard")).With("service.version", version))
	if len(os.Args) > 1 && os.Args[1] == "healthcheck" {
		client := &http.Client{Timeout: 4 * time.Second}
		response, err := client.Get("http://127.0.0.1:" + env("PORT", "8080") + "/readyz")
		if err != nil {
			return fmt.Errorf("healthcheck failed")
		}
		defer response.Body.Close()
		if response.StatusCode != 200 {
			return fmt.Errorf("not ready")
		}
		return nil
	}
	dsn := os.Getenv("DATABASE_URL")
	if dsn == "" {
		return fmt.Errorf("DATABASE_URL is required")
	}
	db, err := sql.Open("postgres", dsn)
	if err != nil {
		return fmt.Errorf("invalid database configuration")
	}
	defer db.Close()
	db.SetMaxOpenConns(10)
	db.SetMaxIdleConns(5)
	db.SetConnMaxLifetime(5 * time.Minute)
	if len(os.Args) > 1 {
		if os.Args[1] != "migrate" || len(os.Args) != 2 {
			return fmt.Errorf("usage: taskboard [migrate|healthcheck]")
		}
		ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
		defer cancel()
		return taskboard.Migrate(ctx, db)
	}
	metrics := taskboard.NewMetrics()
	demo, err := taskboard.ParseDemoConfig(os.Getenv("DEMO_FAILURE_EVERY"), os.Getenv("DEMO_LATENCY"))
	if err != nil {
		return err
	}
	if demo.FailureEvery > 0 || demo.Latency > 0 {
		slog.Warn("demo_behavior_enabled", "failure_every", demo.FailureEvery, "latency", demo.Latency.String())
	}
	handler := taskboard.NewHandlerWithDemo(db, env("STATIC_DIR", "web/dist"), metrics, demo)
	server := &http.Server{Addr: ":" + env("PORT", "8080"), Handler: releaseHeaders(handler, version, os.Getenv("POD_NAME")),
		ReadHeaderTimeout: 5 * time.Second, ReadTimeout: 10 * time.Second, WriteTimeout: 15 * time.Second, IdleTimeout: 60 * time.Second}
	ctx, stop := signal.NotifyContext(context.Background(), syscall.SIGINT, syscall.SIGTERM)
	defer stop()
	runtimeConfig, err := runtimedemo.Parse(os.Getenv("DEMO_GOROUTINES"), os.Getenv("DEMO_HEAP_MIB"))
	if err != nil {
		return err
	}
	stopDemo, err := runtimedemo.Start(ctx, runtimeConfig)
	if err != nil {
		return err
	}
	defer stopDemo()
	if runtimeConfig.Goroutines > 0 || runtimeConfig.HeapMiB > 0 {
		slog.Warn("runtime_demo_enabled", "goroutines", runtimeConfig.Goroutines, "heap_mib", runtimeConfig.HeapMiB)
	}
	metricsServer := &http.Server{Addr: env("METRICS_ADDR", "127.0.0.1:9090"), Handler: metrics.Handler(),
		ReadHeaderTimeout: 5 * time.Second, ReadTimeout: 10 * time.Second, WriteTimeout: 10 * time.Second, IdleTimeout: 30 * time.Second}
	return serve(ctx, server, metricsServer)
}

func env(key, fallback string) string {
	if value := os.Getenv(key); value != "" {
		return value
	}
	return fallback
}
func main() {
	slog.SetDefault(logging.New(os.Stdout, slog.LevelInfo, env("SERVICE_NAME", "taskboard")))
	if err := run(); err != nil {
		slog.Error("application_failed", "reason", err.Error())
		os.Exit(1)
	}
}
