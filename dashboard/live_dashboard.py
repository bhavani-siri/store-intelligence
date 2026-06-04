"""
live_dashboard.py — Real-time terminal dashboard using Rich.
Polls the API every 5 seconds and renders live store metrics.
"""
import time
import os
import httpx
from datetime import datetime
from rich.console import Console
from rich.table import Table
from rich.layout import Layout
from rich.panel import Panel
from rich.live import Live
from rich.text import Text
from rich import box

API_URL = os.getenv("API_URL", "http://localhost:8000")
POLL_INTERVAL = 5  # seconds


def fetch_metrics(store_id: str) -> dict | None:
    try:
        r = httpx.get(f"{API_URL}/stores/{store_id}/metrics", timeout=5)
        r.raise_for_status()
        return r.json()
    except Exception:
        return None


def fetch_health() -> dict | None:
    try:
        r = httpx.get(f"{API_URL}/health", timeout=5)
        r.raise_for_status()
        return r.json()
    except Exception:
        return None


def fetch_anomalies(store_id: str) -> list:
    try:
        r = httpx.get(f"{API_URL}/stores/{store_id}/anomalies", timeout=5)
        r.raise_for_status()
        return r.json().get("anomalies", [])
    except Exception:
        return []


def fetch_funnel(store_id: str) -> dict | None:
    try:
        r = httpx.get(f"{API_URL}/stores/{store_id}/funnel", timeout=5)
        r.raise_for_status()
        return r.json()
    except Exception:
        return None


def build_dashboard(store_ids: list[str]) -> Table:
    now = datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S UTC")

    layout = Table.grid(expand=True)
    layout.add_column()

    # Header
    header = Panel(
        Text(f"🏪  Purplle Store Intelligence — Live Dashboard   {now}", justify="center"),
        style="bold magenta",
    )
    layout.add_row(header)

    for store_id in store_ids:
        metrics = fetch_metrics(store_id)
        anomalies = fetch_anomalies(store_id)
        funnel = fetch_funnel(store_id)

        if not metrics:
            layout.add_row(Panel(f"[red]⚠ {store_id}: No data[/red]", border_style="red"))
            continue

        # Metrics table
        m_table = Table(box=box.ROUNDED, expand=True, show_header=True)
        m_table.add_column("Metric", style="cyan", no_wrap=True)
        m_table.add_column("Value", style="bold white")

        conv_color = "green" if metrics["conversion_rate"] >= 0.2 else "yellow"
        m_table.add_row("Unique Visitors (today)", str(metrics["unique_visitors"]))
        m_table.add_row(
            "Conversion Rate",
            f"[{conv_color}]{metrics['conversion_rate']:.1%}[/{conv_color}]",
        )
        m_table.add_row("Queue Depth", str(metrics["queue_depth"]))
        m_table.add_row("Abandonment Rate", f"{metrics['abandonment_rate']:.1%}")

        # Zone dwell
        if metrics.get("avg_dwell_per_zone"):
            top_zones = sorted(
                metrics["avg_dwell_per_zone"],
                key=lambda z: z["avg_dwell_ms"],
                reverse=True,
            )[:3]
            zone_str = " | ".join(
                f"{z['zone_id']}: {z['avg_dwell_ms']/1000:.0f}s" for z in top_zones
            )
            m_table.add_row("Top Zone Dwell", zone_str)

        # Funnel
        if funnel:
            stages = funnel.get("stages", [])
            funnel_str = " → ".join(
                f"{s['stage']}({s['count']})" for s in stages
            )
            m_table.add_row("Funnel", funnel_str)

        # Anomalies
        anomaly_lines = []
        for a in anomalies[:3]:
            sev = a["severity"]
            color = {"CRITICAL": "red", "WARN": "yellow", "INFO": "blue"}.get(sev, "white")
            anomaly_lines.append(f"[{color}][{sev}][/{color}] {a['anomaly_type']}: {a['description'][:60]}")

        anomaly_text = "\n".join(anomaly_lines) if anomaly_lines else "[green]✓ No anomalies[/green]"

        store_panel = Panel(
            Table.grid(expand=True, padding=(0, 1)).add_row(
                m_table,
                Panel(anomaly_text, title="Anomalies", border_style="yellow"),
            ),
            title=f"[bold]{store_id}[/bold]",
            border_style="blue",
        )
        layout.add_row(store_panel)

    layout.add_row(
        Panel(
            f"[dim]Refreshing every {POLL_INTERVAL}s · API: {API_URL} · Press Ctrl+C to exit[/dim]",
            style="dim",
        )
    )
    return layout


def get_active_stores() -> list[str]:
    health = fetch_health()
    if health and health.get("stores"):
        return [s["store_id"] for s in health["stores"]]
    return ["ST1008"]  # fallback


def main():
    console = Console()
    console.print("[bold magenta]Starting Store Intelligence Dashboard...[/bold magenta]")

    with Live(console=console, refresh_per_second=0.2, screen=True) as live:
        while True:
            try:
                store_ids = get_active_stores()
                table = build_dashboard(store_ids)
                live.update(table)
            except KeyboardInterrupt:
                break
            except Exception as e:
                console.print(f"[red]Dashboard error: {e}[/red]")
            time.sleep(POLL_INTERVAL)


if __name__ == "__main__":
    main()
