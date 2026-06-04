# GitHub Push Guide — Store Intelligence

## One-time setup

```bash
# 1. Create a NEW private repo on GitHub:
#    https://github.com/new
#    Name: store-intelligence
#    Visibility: Private
#    Do NOT initialise with README/gitignore (we already have them)

# 2. Navigate to your project folder
cd store-intelligence

# 3. Initialise git (if not already done)
git init

# 4. Set your identity
git config user.email "your-email@example.com"
git config user.name "bhavani-siri"

# 5. Add remote (replace with your actual repo URL)
git remote add origin https://github.com/bhavani-siri/store-intelligence.git

# 6. Stage all files
git add .

# 7. Verify what will be committed (clips/videos should NOT appear)
git status

# 8. Commit
git commit -m "feat: Store Intelligence API - Purplle Tech Challenge 2026

- YOLOv8n + ByteTrack detection pipeline
- 8 event types with full schema validation
- FastAPI intelligence API (metrics, funnel, heatmap, anomalies, health)
- POS transaction correlation for conversion rate
- Structured logging with trace IDs
- 27 passing tests at 70%+ coverage
- Rich TUI live dashboard
- docker compose up ready"

# 9. Push
git branch -M main
git push -u origin main
```

## Add the reviewer as collaborator

Go to: https://github.com/bhavani-siri/store-intelligence/settings/access

Click **"Add people"** and invite:
```
purplletechchallenge2026@hackerearth.com
```

## After pushing — verify these files exist on GitHub

- [ ] `README.md`
- [ ] `docker-compose.yml`
- [ ] `Dockerfile`
- [ ] `assertions.py`
- [ ] `app/main.py`, `app/models.py`, `app/database.py`
- [ ] `app/routers/` (all 6 routers)
- [ ] `pipeline/detect.py`, `tracker.py`, `emit.py`, `run.sh`
- [ ] `pipeline/pos_correlation.py`
- [ ] `pipeline/store_layout.json`, `pipeline/store_layout_ST1008.json`
- [ ] `tests/` (conftest + 3 test files)
- [ ] `docs/DESIGN.md`, `docs/CHOICES.md`
- [ ] `dashboard/live_dashboard.py`
- [ ] `.gitignore` (verify clips/, *.mp4, *.csv are excluded)

## What NOT to push

The `.gitignore` already excludes these, but double-check:
- `clips/` directory (video files)
- `*.mp4`, `*.avi`, `*.mov`
- `pipeline/output/` (generated event files)
- `POS_-_sample_transactions*.csv`
- `sample_events*.jsonl`
- `*.zip` archives
- `*.pt`, `*.pth` (YOLO model weights)
