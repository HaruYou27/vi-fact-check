/**
 * Client-side logic for VIYA-base Local Fact-Check Studio (Vietnamese UI).
 * Communicates with the local Flask backend (/api/status, /api/verify, /api/verify_source).
 */

(() => {
  'use strict';

  // -------------------------------------------------------------------------
  // Application State & DOM Element Cache
  // -------------------------------------------------------------------------
  let currentMode = 'web';
  let lastPayload = null;
  let toastTimer = null;
  let modelsCatalog = {};
  let historyItems = JSON.parse(localStorage.getItem('viya_history') || '[]');

  const el = {
    themeToggle: document.getElementById('themeToggle'),
    headerModelBadge: document.getElementById('headerModelBadge'),
    modelSelect: document.getElementById('modelSelect'),
    modelStatusHint: document.getElementById('modelStatusHint'),
    tabWeb: document.getElementById('tabWeb'),
    tabManual: document.getElementById('tabManual'),
    webOptionsPanel: document.getElementById('webOptionsPanel'),
    manualOptionsPanel: document.getElementById('manualOptionsPanel'),
    claimInput: document.getElementById('claimInput'),
    clearBtn: document.getElementById('clearBtn'),
    serperKeyInput: document.getElementById('serperKeyInput'),
    toggleKeyVis: document.getElementById('toggleKeyVis'),
    envKeyStatus: document.getElementById('envKeyStatus'),
    numResultsSelect: document.getElementById('numResultsSelect'),
    manualEvidenceInput: document.getElementById('manualEvidenceInput'),
    charCounter: document.getElementById('charCounter'),
    errorBox: document.getElementById('errorBox'),
    errorText: document.getElementById('errorText'),
    verifyBtn: document.getElementById('verifyBtn'),
    verifyIcon: document.getElementById('verifyIcon'),
    verifySpinner: document.getElementById('verifySpinner'),
    verifyBtnText: document.getElementById('verifyBtnText'),
    emptyState: document.getElementById('emptyState'),
    loadingState: document.getElementById('loadingState'),
    loadingTitle: document.getElementById('loadingTitle'),
    loadingSubtitle: document.getElementById('loadingSubtitle'),
    resultsContainer: document.getElementById('resultsContainer'),
    verdictModelTag: document.getElementById('verdictModelTag'),
    verdictBadge: document.getElementById('verdictBadge'),
    confidencePill: document.getElementById('confidencePill'),
    latencyText: document.getElementById('latencyText'),
    verdictDescription: document.getElementById('verdictDescription'),
    probSupportsText: document.getElementById('probSupportsText'),
    probSupportsBar: document.getElementById('probSupportsBar'),
    probRefutesText: document.getElementById('probRefutesText'),
    probRefutesBar: document.getElementById('probRefutesBar'),
    probNeiText: document.getElementById('probNeiText'),
    probNeiBar: document.getElementById('probNeiBar'),
    sourceCount: document.getElementById('sourceCount'),
    sourcesList: document.getElementById('sourcesList'),
    toggleContextBtn: document.getElementById('toggleContextBtn'),
    toggleJsonBtn: document.getElementById('toggleJsonBtn'),
    copyJsonBtn: document.getElementById('copyJsonBtn'),
    contextDrawer: document.getElementById('contextDrawer'),
    jsonDrawer: document.getElementById('jsonDrawer'),
    combinedEvidenceText: document.getElementById('combinedEvidenceText'),
    rawJsonPre: document.getElementById('rawJsonPre'),
    historyList: document.getElementById('historyList'),
    clearHistoryBtn: document.getElementById('clearHistoryBtn'),
    toast: document.getElementById('toast'),
    toastText: document.getElementById('toastText'),
  };

  // -------------------------------------------------------------------------
  // Theme & Notification Utilities
  // -------------------------------------------------------------------------
  function initTheme() {
    const savedTheme = localStorage.getItem('viya_theme');
    const prefersDark = window.matchMedia('(prefers-color-scheme: dark)').matches;
    if (savedTheme === 'dark' || (!savedTheme && prefersDark)) {
      document.documentElement.classList.add('dark');
    }
  }

  function showToast(message) {
    el.toastText.textContent = message;
    el.toast.classList.remove('hidden');
    requestAnimationFrame(() => {
      el.toast.classList.remove('translate-y-2', 'opacity-0');
    });

    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => {
      el.toast.classList.add('translate-y-2', 'opacity-0');
      setTimeout(() => el.toast.classList.add('hidden'), 300);
    }, 2600);
  }

  function escapeHtml(str) {
    return String(str || '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  // -------------------------------------------------------------------------
  // Error & Loading State Helpers
  // -------------------------------------------------------------------------
  function showError(message) {
    el.errorText.textContent = message;
    el.errorBox.classList.remove('hidden');
  }

  function hideError() {
    el.errorBox.classList.add('hidden');
  }

  function setLoading(isLoading, title = '', subtitle = '') {
    el.verifyBtn.disabled = isLoading;
    if (isLoading) {
      el.verifyIcon.classList.add('hidden');
      el.verifySpinner.classList.remove('hidden');
      el.emptyState.classList.add('hidden');
      el.resultsContainer.classList.add('hidden');
      el.loadingTitle.textContent = title;
      el.loadingSubtitle.textContent = subtitle;
      el.loadingState.classList.remove('hidden');
    } else {
      el.verifyIcon.classList.remove('hidden');
      el.verifySpinner.classList.add('hidden');
      el.loadingState.classList.add('hidden');
    }
  }

  // -------------------------------------------------------------------------
  // Mode Switching
  // -------------------------------------------------------------------------
  function setMode(mode) {
    currentMode = mode;
    hideError();

    const activeTabCls =
      'flex items-center justify-center gap-2 py-2.5 px-3 rounded-lg text-xs sm:text-sm font-semibold bg-white dark:bg-slate-800 text-indigo-600 dark:text-indigo-400 shadow-sm transition';
    const inactiveTabCls =
      'flex items-center justify-center gap-2 py-2.5 px-3 rounded-lg text-xs sm:text-sm font-medium text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-slate-200 transition';

    if (mode === 'web') {
      el.tabWeb.className = activeTabCls;
      el.tabManual.className = inactiveTabCls;
      el.webOptionsPanel.classList.remove('hidden');
      el.manualOptionsPanel.classList.add('hidden');
      el.verifyBtnText.textContent = 'Tìm kiếm & Kiểm chứng';
    } else {
      el.tabManual.className = activeTabCls;
      el.tabWeb.className = inactiveTabCls;
      el.manualOptionsPanel.classList.remove('hidden');
      el.webOptionsPanel.classList.add('hidden');
      el.verifyBtnText.textContent = 'Kiểm chứng với bằng chứng thủ công';
    }
  }

  // -------------------------------------------------------------------------
  // Render Verdict, Probability Bars & Retrieved Sources
  // -------------------------------------------------------------------------
  function renderResults(payload) {
    lastPayload = payload;
    const pred = payload.prediction;
    const choice = (pred.choice || 'nei').toLowerCase();
    const probs = pred.probabilities || {};

    const styles = {
      supports: {
        label: 'ỦNG HỘ · XÁC NHẬN ĐÚNG',
        badgeClass:
          'bg-emerald-50 text-emerald-700 border-emerald-200 dark:bg-emerald-950/70 dark:text-emerald-300 dark:border-emerald-800',
        desc: 'Bằng chứng thu thập được xác nhận tuyên bố là đúng.',
      },
      refutes: {
        label: 'BÁC BỎ · THÔNG TIN SAI',
        badgeClass:
          'bg-rose-50 text-rose-700 border-rose-200 dark:bg-rose-950/70 dark:text-rose-300 dark:border-rose-800',
        desc: 'Bằng chứng thu thập được mâu thuẫn hoặc bác bỏ tuyên bố.',
      },
      nei: {
        label: 'CHƯA ĐỦ THÔNG TIN',
        badgeClass:
          'bg-amber-50 text-amber-700 border-amber-200 dark:bg-amber-950/70 dark:text-amber-300 dark:border-amber-800',
        desc: 'Bằng chứng thu thập được chưa đủ cơ sở để xác nhận hay bác bỏ tuyên bố.',
      },
    };

    const activeStyle = styles[choice] || styles.nei;
    el.verdictModelTag.textContent = pred.model_label || el.modelSelect.options[el.modelSelect.selectedIndex]?.text || '';
    el.verdictBadge.textContent = activeStyle.label;
    el.verdictBadge.className = `inline-flex items-center gap-2 px-3.5 py-1.5 rounded-xl text-xs sm:text-sm font-bold border ${activeStyle.badgeClass}`;
    el.verdictDescription.textContent = activeStyle.desc;

    const confPct = ((pred.confidence || 0) * 100).toFixed(1);
    el.confidencePill.textContent = `Độ tin cậy: ${confPct}%`;
    el.latencyText.textContent = `${pred.latency_ms} ms`;

    const pSup = Math.min(100, Math.max(0, (probs.supports || 0) * 100));
    const pRef = Math.min(100, Math.max(0, (probs.refutes || 0) * 100));
    const pNei = Math.min(100, Math.max(0, (probs.nei || 0) * 100));

    el.probSupportsText.textContent = `${pSup.toFixed(1)}%`;
    el.probSupportsBar.style.width = `${pSup}%`;

    el.probRefutesText.textContent = `${pRef.toFixed(1)}%`;
    el.probRefutesBar.style.width = `${pRef}%`;

    el.probNeiText.textContent = `${pNei.toFixed(1)}%`;
    el.probNeiBar.style.width = `${pNei}%`;

    // Render retrieved source cards
    const sources = payload.sources || [];
    el.sourceCount.textContent = sources.length;
    el.sourcesList.innerHTML = '';

    sources.forEach((src, index) => {
      const card = document.createElement('div');
      card.className =
        'p-4 rounded-xl border border-slate-200/80 dark:border-slate-800 bg-slate-50/60 dark:bg-slate-950/60 space-y-2';

      const badgeText =
        src.source_type === 'article'
          ? `Bài báo đã trích xuất (${src.scraped_chars.toLocaleString('vi-VN')} ký tự)`
          : src.source_type === 'manual'
          ? 'Nhập thủ công'
          : 'Đoạn trích tìm kiếm';

      card.innerHTML = `
        <div class="flex flex-wrap items-center justify-between gap-2">
          <div class="flex items-center gap-2 min-w-0">
            <span class="text-xs font-mono font-semibold px-2 py-0.5 rounded bg-indigo-50 dark:bg-indigo-950 text-indigo-600 dark:text-indigo-400">
              #${index + 1}
            </span>
            <span class="text-xs font-semibold text-slate-700 dark:text-slate-300 truncate">${escapeHtml(src.domain)}</span>
            <span class="text-[11px] px-2 py-0.5 rounded-full bg-slate-200/70 dark:bg-slate-800 text-slate-600 dark:text-slate-400">
              ${badgeText}
            </span>
          </div>
          ${
            src.link
              ? `
            <a href="${escapeHtml(src.link)}" target="_blank" rel="noopener noreferrer"
               class="text-xs font-medium text-indigo-600 dark:text-indigo-400 hover:underline inline-flex items-center gap-1">
              <span>Mở</span>
              <svg class="w-3 h-3" fill="none" stroke="currentColor" stroke-width="2" viewBox="0 0 24 24">
                <path stroke-linecap="round" stroke-linejoin="round" d="M13.5 6H5.25A2.25 2.25 0 003 8.25v10.5A2.25 2.25 0 005.25 21h10.5A2.25 2.25 0 0018 18.75V10.5m-10.5 6L21 3m0 0h-5.25M21 3v5.25" />
              </svg>
            </a>
          `
              : ''
          }
        </div>
        <h4 class="text-sm font-semibold text-slate-900 dark:text-slate-100 leading-snug">
          ${escapeHtml(src.title)}
        </h4>
        <p class="text-xs text-slate-600 dark:text-slate-400 line-clamp-3 leading-relaxed">
          ${escapeHtml(src.used_text)}
        </p>
        ${
          sources.length > 1
            ? `
          <div class="pt-1">
            <button type="button" class="single-source-btn text-xs font-semibold text-indigo-600 dark:text-indigo-400 hover:text-indigo-700 dark:hover:text-indigo-300">
              Chỉ kiểm chứng với nguồn này →
            </button>
          </div>
        `
            : ''
        }
      `;

      const singleBtn = card.querySelector('.single-source-btn');
      if (singleBtn) {
        singleBtn.addEventListener('click', () => verifySingleSource(payload.claim, src));
      }

      el.sourcesList.appendChild(card);
    });

    el.combinedEvidenceText.textContent = payload.evidence_used || '';
    el.rawJsonPre.textContent = JSON.stringify(pred.raw_output, null, 2);

    el.emptyState.classList.add('hidden');
    el.resultsContainer.classList.remove('hidden');
  }

  // -------------------------------------------------------------------------
  // Backend API Requests
  // -------------------------------------------------------------------------
  async function handleVerify() {
    hideError();
    const claim = el.claimInput.value.trim();
    if (!claim) {
      showError('Vui lòng nhập tuyên bố cần kiểm chứng.');
      return;
    }

    const selectedModelId = el.modelSelect.value;
    const selectedLabel = modelsCatalog[selectedModelId]?.short_name || selectedModelId;

    const body = {
      model_id: selectedModelId,
      claim,
      mode: currentMode,
      serper_api_key: el.serperKeyInput.value.trim(),
      num_results: parseInt(el.numResultsSelect.value, 10) || 3,
      manual_evidence: el.manualEvidenceInput.value.trim(),
    };

    setLoading(
      true,
      currentMode === 'web'
        ? `Đang tìm web & chạy ${selectedLabel}...`
        : `Đang chạy ${selectedLabel} cục bộ...`,
      currentMode === 'web'
        ? 'Đang lấy bài báo hàng đầu từ Serper.dev và đánh giá cục bộ (lần đầu sẽ nạp mô hình vào RAM)'
        : 'Đang chấm điểm tuyên bố dựa trên bằng chứng bạn nhập'
    );

    try {
      const response = await fetch('/api/verify', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      });
      const data = await response.json();

      if (!response.ok) {
        throw new Error(data.error || 'Kiểm chứng thất bại.');
      }

      renderResults(data);
      saveToHistory(data);
      refreshStatus();
      showToast(`Đã kiểm chứng bằng ${selectedLabel} trong ${data.prediction.latency_ms} ms`);
    } catch (err) {
      showError(err.message);
    } finally {
      setLoading(false);
    }
  }

  async function verifySingleSource(claim, src) {
    hideError();
    const selectedModelId = el.modelSelect.value;
    const selectedLabel = modelsCatalog[selectedModelId]?.short_name || selectedModelId;

    setLoading(
      true,
      `Đang đánh giá lại với ${src.domain} (${selectedLabel})...`,
      'Đang chạy lượt suy luận đơn nguồn'
    );

    try {
      const response = await fetch('/api/verify_source', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          model_id: selectedModelId,
          claim,
          source_text: src.used_text,
        }),
      });
      const data = await response.json();

      if (!response.ok) {
        throw new Error(data.error || 'Kiểm chứng đơn nguồn thất bại.');
      }

      const updatedPayload = {
        ...lastPayload,
        evidence_used: data.evidence_used,
        prediction: data.prediction,
      };
      renderResults(updatedPayload);
      refreshStatus();
      showToast(`Đã cập nhật kết luận theo nguồn ${src.domain}`);
    } catch (err) {
      showError(err.message);
    } finally {
      setLoading(false);
    }
  }

  // -------------------------------------------------------------------------
  // Local Verification History Management
  // -------------------------------------------------------------------------
  function saveToHistory(payload) {
    const entry = {
      claim: payload.claim,
      modelShort: payload.prediction.model_short || 'VIYA',
      verdict: payload.prediction.choice,
      confidence: payload.prediction.confidence,
      timestamp: new Date().toLocaleTimeString('vi-VN', { hour: '2-digit', minute: '2-digit' }),
      payload,
    };
    historyItems = [
      entry,
      ...historyItems.filter((h) => !(h.claim === payload.claim && h.modelShort === entry.modelShort)),
    ].slice(0, 10);
    localStorage.setItem('viya_history', JSON.stringify(historyItems));
    renderHistory();
  }

  function renderHistory() {
    if (!historyItems.length) {
      el.historyList.innerHTML = '<p class="italic text-slate-400">Chưa có lịch sử kiểm chứng.</p>';
      return;
    }

    const badgeColors = {
      supports: 'text-emerald-600 dark:text-emerald-400 bg-emerald-50 dark:bg-emerald-950/70',
      refutes: 'text-rose-600 dark:text-rose-400 bg-rose-50 dark:bg-rose-950/70',
      nei: 'text-amber-600 dark:text-amber-400 bg-amber-50 dark:bg-amber-950/70',
    };

    const verdictLabels = {
      supports: 'ỦNG HỘ',
      refutes: 'BÁC BỎ',
      nei: 'CHƯA ĐỦ TT',
    };

    el.historyList.innerHTML = '';
    historyItems.forEach((item) => {
      const row = document.createElement('button');
      row.type = 'button';
      row.className =
        'w-full text-left p-2.5 rounded-xl border border-slate-100 dark:border-slate-800 hover:bg-slate-50 dark:hover:bg-slate-800/70 transition flex items-center justify-between gap-2';
      const colorCls = badgeColors[item.verdict] || badgeColors.nei;
      const verdictText = verdictLabels[item.verdict] || verdictLabels.nei;

      row.innerHTML = `
        <span class="truncate text-slate-700 dark:text-slate-300 font-medium">${escapeHtml(item.claim)}</span>
        <div class="shrink-0 flex items-center gap-1.5">
          <span class="text-[10px] font-mono px-1.5 py-0.5 rounded bg-slate-100 dark:bg-slate-800 text-slate-500 dark:text-slate-400">
            ${escapeHtml(item.modelShort || 'VIYA')}
          </span>
          <span class="text-[10px] font-bold px-2 py-0.5 rounded-md ${colorCls}">
            ${escapeHtml(verdictText)}
          </span>
        </div>
      `;
      row.addEventListener('click', () => {
        el.claimInput.value = item.claim;
        if (item.payload?.prediction?.model_id && modelsCatalog[item.payload.prediction.model_id]) {
          el.modelSelect.value = item.payload.prediction.model_id;
          updateModelUIState();
        }
        renderResults(item.payload);
      });
      el.historyList.appendChild(row);
    });
  }

  // -------------------------------------------------------------------------
  // Event Listener Wiring & Startup
  // -------------------------------------------------------------------------
  function updateModelUIState() {
    const selectedId = el.modelSelect.value;
    localStorage.setItem('viya_selected_model', selectedId);
    const meta = modelsCatalog[selectedId];
    if (!meta) return;

    if (el.headerModelBadge) {
      el.headerModelBadge.textContent = meta.badge;
    }
    if (meta.loaded) {
      el.modelStatusHint.textContent = 'Đã nạp trong RAM';
      el.modelStatusHint.className = 'text-[11px] font-medium text-emerald-600 dark:text-emerald-400';
    } else if (meta.has_local) {
      el.modelStatusHint.textContent = 'Đã clone cục bộ (nạp khi chạy)';
      el.modelStatusHint.className = 'text-[11px] font-medium text-indigo-600 dark:text-indigo-400';
    } else {
      el.modelStatusHint.textContent = 'Tự tải từ HF khi chạy lần đầu';
      el.modelStatusHint.className = 'text-[11px] font-medium text-amber-600 dark:text-amber-400';
    }
  }

  function refreshStatus() {
    return fetch('/api/status')
      .then((res) => res.json())
      .then((info) => {
        if (Array.isArray(info.models)) {
          modelsCatalog = {};
          info.models.forEach((m) => {
            modelsCatalog[m.id] = m;
          });
          updateModelUIState();
        }

        const keyFileName = info.key_file_name || 'serper_api_key.txt';
        if (info.has_file_serper_key) {
          el.envKeyStatus.textContent = `Đã đọc từ ${keyFileName} (có thể ghi đè)`;
          el.envKeyStatus.classList.replace('text-slate-400', 'text-emerald-600');
          el.serperKeyInput.placeholder = `Đang dùng khóa từ ${keyFileName}`;
        } else {
          el.envKeyStatus.textContent = `Không tìm thấy ${keyFileName}`;
          el.serperKeyInput.placeholder = `Tạo tệp ${keyFileName} hoặc dán khóa tại đây`;
        }
      })
      .catch(() => {});
  }

  function initEventListeners() {
    el.themeToggle.addEventListener('click', () => {
      const isDark = document.documentElement.classList.toggle('dark');
      localStorage.setItem('viya_theme', isDark ? 'dark' : 'light');
    });

    el.modelSelect.addEventListener('change', () => {
      hideError();
      updateModelUIState();
    });

    el.tabWeb.addEventListener('click', () => setMode('web'));
    el.tabManual.addEventListener('click', () => setMode('manual'));

    el.toggleKeyVis.addEventListener('click', () => {
      const isPassword = el.serperKeyInput.type === 'password';
      el.serperKeyInput.type = isPassword ? 'text' : 'password';
      el.toggleKeyVis.textContent = isPassword ? 'Ẩn' : 'Hiện';
    });

    el.serperKeyInput.addEventListener('input', () => {
      localStorage.setItem('viya_serper_key', el.serperKeyInput.value.trim());
    });

    el.manualEvidenceInput.addEventListener('input', () => {
      el.charCounter.textContent = `${el.manualEvidenceInput.value.length} / 3300`;
    });

    el.clearBtn.addEventListener('click', () => {
      el.claimInput.value = '';
      el.manualEvidenceInput.value = '';
      el.charCounter.textContent = '0 / 3300';
      hideError();
    });

    document.querySelectorAll('.sample-btn').forEach((btn) => {
      btn.addEventListener('click', () => {
        el.claimInput.value = btn.getAttribute('data-sample') || '';
        el.manualEvidenceInput.value = btn.getAttribute('data-evidence') || '';
        el.charCounter.textContent = `${el.manualEvidenceInput.value.length} / 3300`;
        hideError();
        showToast('Đã nạp tuyên bố mẫu');
      });
    });

    el.verifyBtn.addEventListener('click', handleVerify);
    el.claimInput.addEventListener('keydown', (e) => {
      if ((e.ctrlKey || e.metaKey) && e.key === 'Enter') {
        handleVerify();
      }
    });

    el.toggleContextBtn.addEventListener('click', () => {
      el.contextDrawer.classList.toggle('hidden');
    });

    el.toggleJsonBtn.addEventListener('click', () => {
      el.jsonDrawer.classList.toggle('hidden');
    });

    el.copyJsonBtn.addEventListener('click', () => {
      if (!lastPayload) return;
      const text = JSON.stringify(lastPayload.prediction.raw_output, null, 2);
      const tempArea = document.createElement('textarea');
      tempArea.value = text;
      document.body.appendChild(tempArea);
      tempArea.select();
      document.execCommand('copy');
      document.body.removeChild(tempArea);
      showToast('Đã sao chép JSON gốc vào bộ nhớ tạm');
    });

    el.clearHistoryBtn.addEventListener('click', () => {
      historyItems = [];
      localStorage.removeItem('viya_history');
      renderHistory();
      showToast('Đã xóa lịch sử');
    });
  }

  function bootstrap() {
    initTheme();
    initEventListeners();
    renderHistory();

    const savedModel = localStorage.getItem('viya_selected_model');
    if (savedModel && el.modelSelect.querySelector(`option[value="${savedModel}"]`)) {
      el.modelSelect.value = savedModel;
    }

    const savedSerperKey = localStorage.getItem('viya_serper_key') || '';
    if (savedSerperKey) {
      el.serperKeyInput.value = savedSerperKey;
    }

    refreshStatus();
  }

  bootstrap();
})();