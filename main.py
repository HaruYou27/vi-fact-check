# Install required dependencies first:
# pip install flask laya transformers torch requests beautifulsoup4
#
# Run the local server:
# python viya_web_ui.py
# Then open http://127.0.0.1:8000 in your browser.

import os
import time
import threading
from pathlib import Path
from urllib.parse import urlparse

# Prevent Hugging Face from importing TensorFlow unnecessarily
os.environ.setdefault("USE_TF", "0")

import requests
import torch
from bs4 import BeautifulSoup
from flask import Flask, request, jsonify, render_template
from transformers import AutoTokenizer, AutoModelForSequenceClassification
import laya

# ---------------------------------------------------------------------------
# Configuration & Multi-Model Registry
# ---------------------------------------------------------------------------
SERPER_KEY_FILE = os.getenv("SERPER_KEY_FILE", "serper_api_key.txt")
HOST = os.getenv("VIYA_HOST", "127.0.0.1")
PORT = int(os.getenv("VIYA_PORT", "8000"))
MAX_EVIDENCE_CHARS = 3300  # Keeps total prompt safely within context limits
DEFAULT_MODEL_ID = "viya-base"

# Supported fact-checking models (prefers local cloned folders if present, else Hugging Face Hub)
MODEL_CONFIGS = {
    "viya-base": {
        "id": "viya-base",
        "label": "hiepho/viya-base",
        "short_name": "VIYA-base",
        "badge": "307M · Laya",
        "backend": "laya",
        "hf_repo": "hiepho/viya-base",
        "local_dir": os.getenv("VIYA_MODEL_PATH", "./viya-base"),
        "require_local": True,
    },
    "cafebert-vifactcheck-fc": {
        "id": "cafebert-vifactcheck-fc",
        "label": "BaoNhan/cafebert-ViFactCheck-FC",
        "short_name": "CafeBERT-FC",
        "badge": "560M · CafeBERT",
        "backend": "transformers",
        "hf_repo": "BaoNhan/cafebert-ViFactCheck-FC",
        "local_dir": os.getenv("CAFEBERT_MODEL_PATH", "./cafebert-ViFactCheck-FC"),
        "max_length": 256,
        "require_local": False,
    },
    "bn-newsbert-vifactcheck-fc": {
        "id": "bn-newsbert-vifactcheck-fc",
        "label": "BaoNhan/bn-newsbert-ViFactCheck-FC",
        "short_name": "BN-NewsBERT-FC",
        "badge": "560M · BN-NewsBERT",
        "backend": "transformers",
        "hf_repo": "BaoNhan/bn-newsbert-ViFactCheck-FC",
        "local_dir": os.getenv("NEWSBERT_MODEL_PATH", "./bn-newsbert-ViFactCheck-FC"),
        "max_length": 256,
        "require_local": False,
    },
    "vibert-base-cased-vifactcheck-fc": {
        "id": "vibert-base-cased-vifactcheck-fc",
        "label": "BaoNhan/vibert-base-cased-ViFactCheck-FC",
        "short_name": "ViBERT-FC",
        "badge": "115M · ViBERT",
        "backend": "transformers",
        "hf_repo": "BaoNhan/vibert-base-cased-ViFactCheck-FC",
        "local_dir": os.getenv("VIBERT_MODEL_PATH", "./vibert-base-cased-ViFactCheck-FC"),
        "max_length": 256,
        "require_local": False,
    },
}


def load_serper_api_key() -> str:
    """Read the Serper.dev API key from a local text file (ignoring blank/comment lines)."""
    key_path = Path(SERPER_KEY_FILE).expanduser()
    if key_path.is_file():
        for line in key_path.read_text(encoding="utf-8").splitlines():
            cleaned = line.strip()
            if cleaned and not cleaned.startswith("#"):
                return cleaned
    return os.getenv("SERPER_API_KEY", "").strip()


def inspect_local_model_dir(configured_path: str, allow_cwd_fallback: bool = False) -> tuple[bool, str]:
    """
    Check whether a locally cloned model folder exists with real weight files
    (not unpulled ~135-byte Git LFS pointer files).
    """
    candidate = Path(configured_path).expanduser()
    if allow_cwd_fallback and not candidate.exists() and (Path(".") / "config.json").exists():
        candidate = Path(".")

    if not candidate.exists() or not candidate.is_dir():
        return False, str(candidate.resolve())

    weight_files = list(candidate.glob("*.safetensors")) + list(candidate.glob("pytorch_model*.bin"))
    if not weight_files:
        return False, str(candidate.resolve())

    if all(wf.stat().st_size < 10_000 for wf in weight_files):
        raise RuntimeError(
            f"Weight file '{weight_files[0].name}' in '{candidate.resolve()}' is an unpulled Git LFS pointer. "
            f"Run 'git lfs install && git lfs pull' inside that folder first."
        )

    return True, str(candidate.resolve())


app = Flask(__name__)
loaded_models: dict[str, dict] = {}
registry_lock = threading.Lock()
DEVICE = torch.device("cuda" if torch.cuda.is_available() else "cpu")


def get_or_load_model(model_id: str) -> dict:
    """Load and cache the requested model in memory (thread-safe)."""
    if model_id not in MODEL_CONFIGS:
        raise ValueError(f"Mô hình không được hỗ trợ: '{model_id}'.")

    if model_id in loaded_models:
        return loaded_models[model_id]

    with registry_lock:
        if model_id in loaded_models:
            return loaded_models[model_id]

        cfg = MODEL_CONFIGS[model_id]
        has_local, local_path = inspect_local_model_dir(
            cfg["local_dir"],
            allow_cwd_fallback=(model_id == "viya-base"),
        )

        if cfg.get("require_local") and not has_local:
            raise FileNotFoundError(
                f"Không tìm thấy thư mục mô hình cục bộ tại '{local_path}'. "
                "Hãy cập nhật VIYA_MODEL_PATH hoặc clone kho mô hình về máy."
            )

        source = local_path if has_local else cfg["hf_repo"]
        print(f"[Fact-Check Studio] Loading '{cfg['label']}' from '{source}'...")
        t0 = time.perf_counter()

        if cfg["backend"] == "laya":
            prev_hf_offline = os.environ.get("HF_HUB_OFFLINE")
            prev_tf_offline = os.environ.get("TRANSFORMERS_OFFLINE")
            try:
                if has_local:
                    os.environ["HF_HUB_OFFLINE"] = "1"
                    os.environ["TRANSFORMERS_OFFLINE"] = "1"
                model_obj = laya.load(source)
            finally:
                if prev_hf_offline is None:
                    os.environ.pop("HF_HUB_OFFLINE", None)
                else:
                    os.environ["HF_HUB_OFFLINE"] = prev_hf_offline
                if prev_tf_offline is None:
                    os.environ.pop("TRANSFORMERS_OFFLINE", None)
                else:
                    os.environ["TRANSFORMERS_OFFLINE"] = prev_tf_offline

            entry = {
                "backend": "laya",
                "model": model_obj,
                "source": source,
                "lock": threading.Lock(),
            }
        else:
            # Load Hugging Face sequence classification model (CafeBERT / BN-NewsBERT / ViBERT ViFactCheck-FC)
            try:
                tokenizer = AutoTokenizer.from_pretrained(source, use_fast=False, local_files_only=has_local)
            except Exception:
                tokenizer = AutoTokenizer.from_pretrained(source, local_files_only=has_local)

            hf_model = AutoModelForSequenceClassification.from_pretrained(
                source,
                local_files_only=has_local,
            )
            hf_model.to(DEVICE)
            hf_model.eval()

            entry = {
                "backend": "transformers",
                "tokenizer": tokenizer,
                "model": hf_model,
                "source": source,
                "max_length": cfg.get("max_length", 256),
                "lock": threading.Lock(),
            }

        elapsed = time.perf_counter() - t0
        print(f"[Fact-Check Studio] '{cfg['label']}' ready in {elapsed:.2f}s (device={DEVICE}).")
        loaded_models[model_id] = entry
        return entry


# Pre-warm default local model on startup if available
try:
    get_or_load_model(DEFAULT_MODEL_ID)
except Exception as startup_err:
    print(f"[Fact-Check Studio] Note: Default model '{DEFAULT_MODEL_ID}' not pre-loaded ({startup_err}).")


# ---------------------------------------------------------------------------
# Web Search & Scraping Helpers
# ---------------------------------------------------------------------------
def extract_domain(url: str) -> str:
    """Extract clean hostname from a URL."""
    try:
        netloc = urlparse(url).netloc
        return netloc.removeprefix("www.") or "Nguồn Web"
    except Exception:
        return "Nguồn Web"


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
        raise PermissionError("Khóa API Serper.dev không hợp lệ hoặc không có quyền truy cập.")
    resp.raise_for_status()

    data = resp.json()
    organic = data.get("organic", [])
    sources = []

    for item in organic[:num_results]:
        link = item.get("link", "")
        title = item.get("title", "Nguồn không có tiêu đề")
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


def normalize_label_key(raw_label: str) -> str:
    """Map model-specific label names ('supported', 'refuted', 'not_enough_information') to UI keys."""
    label = str(raw_label).strip().lower()
    if "support" in label or label == "label_0":
        return "supports"
    if "refut" in label or label == "label_1":
        return "refutes"
    return "nei"


def run_model_inference(model_id: str, claim: str, evidence: str) -> dict:
    """Execute thread-safe local forward pass on the selected fact-checking model."""
    cfg = MODEL_CONFIGS.get(model_id)
    if not cfg:
        raise ValueError(f"Không tìm thấy mô hình '{model_id}'.")

    entry = get_or_load_model(model_id)

    if entry["backend"] == "laya":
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

        with entry["lock"]:
            t0 = time.perf_counter()
            raw_output = entry["model"].predict(state, questions)
            latency_ms = round((time.perf_counter() - t0) * 1000, 1)

        verdict_obj = raw_output.get("answers", {}).get("verdict", {})
        choice = verdict_obj.get("choice", "nei")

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
            "model_id": cfg["id"],
            "model_label": cfg["label"],
            "model_short": cfg["short_name"],
            "choice": choice,
            "confidence": float(confidence),
            "probabilities": probabilities,
            "abstain": bool(verdict_obj.get("abstain", False)),
            "prediction_set": verdict_obj.get("prediction_set", []),
            "latency_ms": latency_ms,
            "raw_output": raw_output,
        }

    # Transformers sequence classification backend (CafeBERT / BN-NewsBERT / ViBERT ViFactCheck-FC)
    tokenizer = entry["tokenizer"]
    hf_model = entry["model"]
    max_length = entry["max_length"]

    with entry["lock"]:
        t0 = time.perf_counter()
        inputs = tokenizer(
            claim,
            evidence,
            return_tensors="pt",
            truncation="longest_first",
            max_length=max_length,
        )
        inputs = {k: v.to(DEVICE) for k, v in inputs.items()}

        with torch.no_grad():
            outputs = hf_model(**inputs)
            logits = outputs.logits[0]
            probs_tensor = logits.softmax(dim=-1)

        probs_list = probs_tensor.detach().cpu().tolist()
        logits_list = logits.detach().cpu().tolist()
        latency_ms = round((time.perf_counter() - t0) * 1000, 1)

    id2label = getattr(hf_model.config, "id2label", None) or {
        0: "supported",
        1: "refuted",
        2: "not_enough_information",
    }

    probabilities = {"supports": 0.0, "refutes": 0.0, "nei": 0.0}
    label_probs_raw = {}
    for idx, prob_val in enumerate(probs_list):
        raw_lbl = id2label.get(idx, id2label.get(str(idx), f"LABEL_{idx}"))
        label_probs_raw[str(raw_lbl)] = round(float(prob_val), 6)
        probabilities[normalize_label_key(raw_lbl)] = float(prob_val)

    pred_idx = int(probs_tensor.argmax().item())
    predicted_raw_label = str(id2label.get(pred_idx, id2label.get(str(pred_idx), f"LABEL_{pred_idx}")))
    choice = normalize_label_key(predicted_raw_label)
    confidence = float(probs_list[pred_idx])

    raw_output = {
        "model": cfg["label"],
        "device": str(DEVICE),
        "max_length": max_length,
        "predicted_id": pred_idx,
        "predicted_label": predicted_raw_label,
        "probabilities": label_probs_raw,
        "logits": [round(float(x), 6) for x in logits_list],
    }

    return {
        "model_id": cfg["id"],
        "model_label": cfg["label"],
        "model_short": cfg["short_name"],
        "choice": choice,
        "confidence": confidence,
        "probabilities": probabilities,
        "abstain": False,
        "prediction_set": [],
        "latency_ms": latency_ms,
        "raw_output": raw_output,
    }


# ---------------------------------------------------------------------------
# Flask API Endpoints
# ---------------------------------------------------------------------------
@app.route("/api/status", methods=["GET"])
def api_status():
    """Return local server, available models, and API key file status."""
    has_saved_key = bool(load_serper_api_key())
    models_info = []
    for mid, cfg in MODEL_CONFIGS.items():
        try:
            has_local, local_path = inspect_local_model_dir(
                cfg["local_dir"],
                allow_cwd_fallback=(mid == "viya-base"),
            )
        except Exception:
            has_local, local_path = False, cfg["local_dir"]

        models_info.append({
            "id": mid,
            "label": cfg["label"],
            "short_name": cfg["short_name"],
            "badge": cfg["badge"],
            "backend": cfg["backend"],
            "loaded": mid in loaded_models,
            "has_local": has_local,
            "local_dir": local_path,
        })

    return jsonify({
        "status": "ready",
        "device": str(DEVICE),
        "default_model": DEFAULT_MODEL_ID,
        "models": models_info,
        "has_file_serper_key": has_saved_key,
        "key_file_name": SERPER_KEY_FILE,
        "max_evidence_chars": MAX_EVIDENCE_CHARS,
    })


@app.route("/api/verify", methods=["POST"])
def api_verify():
    """Verify a claim using live web search (Serper) or user-supplied manual evidence."""
    data = request.get_json(silent=True) or {}
    model_id = (data.get("model_id") or DEFAULT_MODEL_ID).strip()
    claim = (data.get("claim") or "").strip()
    mode = (data.get("mode") or "web").strip()
    manual_evidence = (data.get("manual_evidence") or "").strip()
    client_api_key = (data.get("serper_api_key") or "").strip()
    num_results = int(data.get("num_results") or 3)

    if not claim:
        return jsonify({"error": "Vui lòng nhập tuyên bố cần kiểm chứng."}), 400

    try:
        if mode == "manual":
            if not manual_evidence:
                return jsonify({"error": "Vui lòng nhập nội dung bằng chứng ở chế độ Nhập thủ công."}), 400
            evidence = manual_evidence[:MAX_EVIDENCE_CHARS]
            sources = [{
                "title": "Bằng chứng nhập thủ công",
                "link": "",
                "domain": "Nhập cục bộ",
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
                        f"Không tìm thấy khóa API Serper.dev. Hãy dán khóa vào tệp '{SERPER_KEY_FILE}' "
                        "hoặc nhập trực tiếp vào ô trên giao diện web."
                    )
                }), 400

            sources = fetch_serper_sources(claim, api_key, num_results=num_results)
            if not sources:
                return jsonify({
                    "error": "Không tìm thấy kết quả web nào cho tuyên bố này. Hãy thử diễn đạt lại."
                }), 404

            evidence = build_combined_evidence(sources, max_chars=MAX_EVIDENCE_CHARS)

        prediction = run_model_inference(model_id, claim, evidence)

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
        return jsonify({"error": f"Yêu cầu tìm kiếm web thất bại: {req_err}"}), 502
    except Exception as exc:
        return jsonify({"error": f"Lỗi suy luận: {exc}"}), 500


@app.route("/api/verify_source", methods=["POST"])
def api_verify_source():
    """Re-run inference against a single selected source text using the active model."""
    data = request.get_json(silent=True) or {}
    model_id = (data.get("model_id") or DEFAULT_MODEL_ID).strip()
    claim = (data.get("claim") or "").strip()
    source_text = (data.get("source_text") or "").strip()

    if not claim or not source_text:
        return jsonify({"error": "Cần cung cấp đầy đủ cả tuyên bố và nội dung nguồn."}), 400

    try:
        evidence = source_text[:MAX_EVIDENCE_CHARS]
        prediction = run_model_inference(model_id, claim, evidence)
        return jsonify({
            "evidence_used": evidence,
            "prediction": prediction,
        })
    except Exception as exc:
        return jsonify({"error": f"Lỗi suy luận: {exc}"}), 500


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