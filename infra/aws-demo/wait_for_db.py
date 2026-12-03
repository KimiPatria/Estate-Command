"""Hold the app back until its databases answer.

After a server restart Docker starts the containers together. The app drops the
staging database if it cannot reach it while starting, so it must not start
first. Gives up after five minutes and lets the app start with what is there.
"""
import os
import time

from sqlalchemy import create_engine, text

waiting = [k for k in ("DATABASE_URL", "DATABASE_URL_BA", "DATABASE_URL_STAGING") if os.getenv(k)]
deadline = time.time() + 300
while waiting and time.time() < deadline:
    for key in list(waiting):
        try:
            engine = create_engine(os.environ[key])
            with engine.connect() as conn:
                conn.execute(text("SELECT 1"))
            engine.dispose()
            waiting.remove(key)
        except Exception:
            pass
    if waiting:
        time.sleep(3)
print("databases ready" if not waiting else f"still not answering: {', '.join(waiting)}", flush=True)
