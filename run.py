"""One-command launcher:  python run.py   ->  http://localhost:8000"""
import os, sys, webbrowser, threading
ROOT = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, os.path.join(ROOT, "backend"))
import uvicorn

if __name__ == "__main__":
    import seed; seed.main()
    port = int(os.getenv("PORT", "8000"))
    threading.Timer(1.5, lambda: webbrowser.open(f"http://localhost:{port}")).start()
    uvicorn.run("app.main:app", host="127.0.0.1", port=port, app_dir=os.path.join(ROOT, "backend"))
