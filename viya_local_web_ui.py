# Install required dependencies first:
# pip install flask laya requests beautifulsoup4
#
# Run the local server:
# python viya_web_ui.py
# Then open http://127.0.0.1:8000 in your browser.

import os
import time
import threading
from pathlib import Path
from urllib.parse import urlparse

# Prevent Hugging Face from deadlocking with TensorFlow or hitting the network on load
os.environ.setdefault("USE_TF", "0")
os.environ.setdefault("HF_HUB_OFFLINE", "1")
os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")

import requests
from bs4 import BeautifulSoup
from flask import Flask, request, jsonify, render_template
import laya

# ---------------------------------------------------------------------------
# Configuration & Local Model Initialization
# ---------------------------------------------------------------------------
# Point this to the folder where you ran `git clone https://huggingface.co/hiepho/viya-base`
MODEL_PATH = os.getenv("VIYA_MODEL_PATH", "./viya-base")
SERPER_KEY_FILE = os.getenv("SERPER_KEY_FILE", "serper_api_key.txt")
HOST = os.getenv("VIYA_HOST", "127.0.0.1")
PORT = int(os.getenv("VIYA_PORT", "8000"))
MAX_EVIDENCE_CHARS = 3300  # Keeps total prompt safely within VIYA's 1,024-token limit


def load_serper_api_key() -> str:
    """Read the Serper.dev API key from a local text file (ignoring blank/comment lines)."""
    key_path = Path(SERPER_KEY_FILE).expanduser()
    if key_path.is_file():
        for line in key_path.read_text(encoding="utf-8").splitlines():
            cleaned = line.strip()
            if cleaned and not cleaned.startswith("#"):
                return cleaned
    return os.getenv("SERPER_API_KEY", "").strip()


def resolve_local_model_dir(configured_path: str) -> str:
    """Validate and resolve the local cloned model directory before calling laya.load()."""
    candidate = Path(configured_path).expanduser()

    # Fallback: if running inside the cloned repo root itself, detect config.json + weights
    if not candidate.exists() and (Path(".") / "config.json").exists():
        candidate = Path(".")

    if not candidate.exists() or not candidate.is_dir():
        raise FileNotFoundError(
            f"Local model directory not found at '{candidate.resolve()}'. "
            "Update MODEL_PATH in viya_web_ui.py (or set VIYA_MODEL_PATH) to your cloned folder."
        )

    # Guard against unpulled Git LFS pointer files (~135 bytes instead of ~1.2 GB weights)
    weight_files = list(candidate.glob("*.safetensors")) + list(candidate.glob("pytorch_model*.bin"))
    if not weight_files:
        raise FileNotFoundError(
            f"No model weight files (*.safetensors) found in '{candidate.resolve()}'."
        )
    if all(wf.stat().st_size < 10_000 for wf in weight_files):
        raise RuntimeError(
            f"Weight file '{weight_files[0].name}' is a tiny Git LFS pointer, not the actual model. "
            f"Run 'git lfs install && git lfs pull' inside '{candidate.resolve()}' first."
        )

    return str(candidate.resolve())


LOCAL_MODEL_DIR = resolve_local_model_dir(MODEL_PATH)

app = Flask(__name__)
model_lock = threading.Lock()

print(f"[VIYA Web UI] Loading model from local disk '{LOCAL_MODEL_DIR}'...")
load_start = time.perf_counter()
viya_model = laya.load(LOCAL_MODEL_DIR)
load_elapsed = time.perf_counter() - load_start
print(f"[VIYA Web UI] Local model loaded and ready in {load_elapsed:.2f}s.")


# ---------------------------------------------------------------------------
# Web Search & Scraping Helpers
# ---------------------------------------------------------------------------
def extract_domain(url: str) -> str:
    """Extract clean hostname from a URL."""
    try:
        netloc = urlparse(url).netloc
        return netloc.removeprefix("www.") or "Web Source"
    except Exception:
        return "Web Source"


def scrape_article_text(url: str, timeout: int = 6) -> str:
    """Fetch a webpage and extract meaningful paragraph text."""
    try:
        headers = {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/124.0.0.0 Safari/537.36"
            )
        }
        resp = requests.get(url, headers=headers, timeout=timeout)
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "html.parser")
        paragraphs = [
            p.get_text(" ", strip=True)
            for p in soup.find_all("p")
            if len(p.get_text(strip=True)) > 35
        ]
        return " ".join(paragraphs)
    except Exception:
        return ""


def fetch_serper_sources(claim: str, api_key: str, num_results: int = 3) -> list[dict]:
    """
    Query Serper.dev for live Vietnamese/English search results and scrape article text.
    Returns a list of source dicts with title, link, domain, snippet, scraped_text, and used_text.
    """
    search_url = "https://google.serper.dev/search"
    payload = {
        "q": claim,
        "gl": "vn",
        "hl": "vi",
        "num": max(1, min(num_results, 6)),
    }
    headers = {
        "X-API-KEY": api_key,
        "Content-Type": "application/json",
    }

    resp = requests.post(search_url, json=payload, headers=headers, timeout=12)
    if resp.status_code == 401 or resp.status_code == 403:
        raise PermissionError("Invalid or unauthorized Serper.dev API key.")
    resp.raise_for_status()

    data = resp.json()
    organic = data.get("organic", [])
    sources = []

    for item in organic[:num_results]:
        link = item.get("link", "")
        title = item.get("title", "Untitled Source")
        snippet = item.get("snippet", "")
        scraped = scrape_article_text(link) if link else ""

        # Use scraped article body when available; otherwise fall back to search snippet
        if len(scraped) >= 140:
            used_text = scraped
            source_type = "article"
        else:
            used_text = f"{title}. {snippet}".strip()
            source_type = "snippet"

        sources.append({
            "title": title,
            "link": link,
            "domain": extract_domain(link),
            "snippet": snippet,
            "scraped_chars": len(scraped),
            "source_type": source_type,
            "used_text": used_text[:MAX_EVIDENCE_CHARS],
        })

    return sources


def build_combined_evidence(sources: list[dict], max_chars: int = MAX_EVIDENCE_CHARS) -> str:
    """Combine multiple retrieved sources cleanly within VIYA's context budget."""
    if not sources:
        return ""

    # Allocate budget proportionally, prioritizing the top-ranked article
    chunks = []
    remaining = max_chars
    for idx, src in enumerate(sources):
        if remaining <= 120:
            break
        share = int(max_chars * 0.65) if idx == 0 else max(350, remaining // (len(sources) - idx))
        text_slice = src["used_text"][:min(share, remaining)].strip()
        if text_slice:
            chunks.append(f"[{src['domain']}] {text_slice}")
            remaining -= len(text_slice) + len(src["domain"]) + 4

    return "\n\n".join(chunks)[:max_chars]


def run_viya_inference(claim: str, evidence: str) -> dict:
    """Execute thread-safe local forward pass on hiepho/viya-base."""
    state = {
        "claim": claim,
        "evidence": evidence,
    }
    questions = {
        "verdict": {
            "type": "choice",
            "instructions": "Đối chiếu `claim` với `evidence`: bằng chứng nói gì?",
            "criteria": {
                "supports": "bằng chứng xác nhận khẳng định là đúng",
                "refutes": "bằng chứng cho thấy khẳng định là sai",
                "nei": "bằng chứng không đủ để kết luận đúng hay sai",
            },
        }
    }

    with model_lock:
        t0 = time.perf_counter()
        raw_output = viya_model.predict(state, questions)
        latency_ms = round((time.perf_counter() - t0) * 1000, 1)

    verdict_obj = raw_output.get("answers", {}).get("verdict", {})
    choice = verdict_obj.get("choice", "nei")

    # Normalize probability dictionary across laya runtime versions
    raw_probs = (
        verdict_obj.get("probs")
        or verdict_obj.get("probabilities")
        or verdict_obj.get("scores")
        or {}
    )
    probabilities = {
        "supports": float(raw_probs.get("supports", 0.0)),
        "refutes": float(raw_probs.get("refutes", 0.0)),
        "nei": float(raw_probs.get("nei", 0.0)),
    }

    confidence = verdict_obj.get("confidence")
    if confidence is None:
        confidence = probabilities.get(choice, 0.0)

    return {
        "choice": choice,
        "confidence": float(confidence),
        "probabilities": probabilities,
        "abstain": bool(verdict_obj.get("abstain", False)),
        "prediction_set": verdict_obj.get("prediction_set", []),
        "latency_ms": latency_ms,
        "raw_output": raw_output,
    }


# ---------------------------------------------------------------------------
# Flask API Endpoints
# ---------------------------------------------------------------------------
@app.route("/api/status", methods=["GET"])
def api_status():
    """Return local server, model, and API key file status."""
    has_saved_key = bool(load_serper_api_key())
    return jsonify({
        "status": "ready",
        "model_id": LOCAL_MODEL_DIR,
        "has_file_serper_key": has_saved_key,
        "key_file_name": SERPER_KEY_FILE,
        "max_evidence_chars": MAX_EVIDENCE_CHARS,
    })


@app.route("/api/verify", methods=["POST"])
def api_verify():
    """Verify a claim using live web search (Serper) or user-supplied manual evidence."""
    data = request.get_json(silent=True) or {}
    claim = (data.get("claim") or "").strip()
    mode = (data.get("mode") or "web").strip()
    manual_evidence = (data.get("manual_evidence") or "").strip()
    client_api_key = (data.get("serper_api_key") or "").strip()
    num_results = int(data.get("num_results") or 3)

    if not claim:
        return jsonify({"error": "Please enter a claim to verify."}), 400

    try:
        if mode == "manual":
            if not manual_evidence:
                return jsonify({"error": "Please provide evidence text in Manual Evidence mode."}), 400
            evidence = manual_evidence[:MAX_EVIDENCE_CHARS]
            sources = [{
                "title": "Manual User Evidence",
                "link": "",
                "domain": "Local Input",
                "snippet": evidence[:220],
                "scraped_chars": len(evidence),
                "source_type": "manual",
                "used_text": evidence,
            }]
        else:
            api_key = client_api_key or load_serper_api_key()
            if not api_key:
                return jsonify({
                    "error": (
                        f"Serper.dev API key not found. Paste your key into '{SERPER_KEY_FILE}' "
                        "or enter it in the Web UI input box."
                    )
                }), 400

            sources = fetch_serper_sources(claim, api_key, num_results=num_results)
            if not sources:
                return jsonify({
                    "error": "No web results were found for this claim. Try rephrasing it."
                }), 404

            evidence = build_combined_evidence(sources, max_chars=MAX_EVIDENCE_CHARS)

        prediction = run_viya_inference(claim, evidence)

        return jsonify({
            "claim": claim,
            "mode": mode,
            "evidence_used": evidence,
            "sources": sources,
            "prediction": prediction,
        })

    except PermissionError as auth_err:
        return jsonify({"error": str(auth_err)}), 401
    except requests.RequestException as req_err:
        return jsonify({"error": f"Web search request failed: {req_err}"}), 502
    except Exception as exc:
        return jsonify({"error": f"Inference error: {exc}"}), 500


@app.route("/api/verify_source", methods=["POST"])
def api_verify_source():
    """Re-run VIYA inference against a single selected source text."""
    data = request.get_json(silent=True) or {}
    claim = (data.get("claim") or "").strip()
    source_text = (data.get("source_text") or "").strip()

    if not claim or not source_text:
        return jsonify({"error": "Both claim and source_text are required."}), 400

    try:
        evidence = source_text[:MAX_EVIDENCE_CHARS]
        prediction = run_viya_inference(claim, evidence)
        return jsonify({
            "evidence_used": evidence,
            "prediction": prediction,
        })
    except Exception as exc:
        return jsonify({"error": f"Inference error: {exc}"}), 500


# ---------------------------------------------------------------------------
# Web UI Route (Renders templates/index.html)
# ---------------------------------------------------------------------------
@app.route("/", methods=["GET"])
def index():
    """Serve the separated HTML/CSS/JS local web UI."""
    return render_template("index.html")


if __name__ == "__main__":
    print(f"[VIYA Web UI] Open http://{HOST}:{PORT} in your browser")
    app.run(host=HOST, port=PORT, debug=False, threaded=True)