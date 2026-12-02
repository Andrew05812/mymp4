#!/bin/sh
# Detached runner: wait for QA app, run deep user session, mark result.
rm -f /tmp/qa_user_done /tmp/qa_user_log
for i in $(seq 1 150); do
  if curl -fsS --max-time 3 http://127.0.0.1:8092/healthz >/dev/null 2>&1; then
    break
  fi
  sleep 4
done
if ! curl -fsS --max-time 3 http://127.0.0.1:8092/healthz >/dev/null 2>&1; then
  echo "NOT_READY" > /tmp/qa_user_done
  exit 1
fi
docker exec -e DISPLAY=:99 -e QA_BASE=http://127.0.0.1:8092 \
  -e QA_OUT=/artifacts/session-7-user \
  qa-qa-browser-1 python3 /work/tests/e2e/user_session.py > /tmp/qa_user_log 2>&1
echo "EXIT=$?" > /tmp/qa_user_done
