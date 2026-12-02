#!/bin/sh
# Re-run session 7: fresh fixture seed, then deep user session.
LOG=/tmp/qa_s7.log
: > "$LOG"
echo "== restart fixture $(date)" >> "$LOG"
docker restart qa-qa-app-1 >> "$LOG" 2>&1
for i in $(seq 1 60); do
  curl -fsS --max-time 3 http://127.0.0.1:8092/healthz >/dev/null 2>&1 && break
  sleep 2
done
curl -fsS --max-time 3 http://127.0.0.1:8092/healthz >> "$LOG" 2>&1 || { echo NOT_READY >> /tmp/qa_s7_done; exit 1; }
rm -f /home/adelf/projects/tg-video/docs/qa/3.5.1/session-7-user/*.png \
      /home/adelf/projects/tg-video/docs/qa/3.5.1/session-7-user/session.json
docker exec -e DISPLAY=:99 -e QA_BASE=http://127.0.0.1:8092 \
  -e QA_OUT=/artifacts/session-7-user \
  qa-qa-browser-1 python3 -u /work/tests/e2e/user_session.py >> "$LOG" 2>&1
echo "EXIT=$?" >> /tmp/qa_s7_done
