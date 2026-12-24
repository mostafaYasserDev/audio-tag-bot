(() => {
  'use strict';

  const tokenMeta = document.querySelector('meta[name="setup-token"]');
  const TOKEN_KEY = tokenMeta ? tokenMeta.getAttribute('content') || '' : '';
  const $ = (id) => document.getElementById(id);

  const TOKEN_RE = /^\d+:[A-Za-z0-9_-]{20,}$/;
  const ID_RE = /^\d{4,20}$/;
  const MULTI_ID_RE = /^\d{4,20}(?:[\s,;]+\d{4,20})*$/;
  const API_ID_RE = /^\d{4,12}$/;
  const API_HASH_RE = /^[0-9a-fA-F]{32}$/;

  const els = {
    statusPill: $('statusPill'),
    statusPillText: $('statusPillText'),
    alert: $('alert'),
    wizard: $('wizard'),
    successView: $('successView'),
    stepper: $('stepper'),
    stepperFill: $('stepperFill'),
    stepperItems: Array.from(document.querySelectorAll('.stepper-item')),
    stepItems: [null, $('step1'), $('step2'), $('step3'), $('step4')],
    stepHeads: Array.from(document.querySelectorAll('[data-step-head]')),

    token: $('token'),
    ownerId: $('ownerId'),
    apiId: $('apiId'),
    apiHash: $('apiHash'),
    toggleToken: $('toggleToken'),
    verifyBtn: $('verifyBtn'),
    ownerNextBtn: $('ownerNextBtn'),
    apiNextBtn: $('apiNextBtn'),
    skipApiBtn: $('skipApiBtn'),
    tokenState: $('tokenState'),
    ownerState: $('ownerState'),
    apiInputState: $('apiInputState'),

    step1Summary: $('step1Summary'),
    step2Summary: $('step2Summary'),
    step3Summary: $('step3Summary'),
    step4Summary: $('step4Summary'),

    readyToken: $('readyToken'),
    readyOwner: $('readyOwner'),
    readyApi: $('readyApi'),

    saveAndStartBtn: $('saveAndStartBtn'),
    launchPanel: $('launchPanel'),
    launchItems: [$('launchStep1'), $('launchStep2'), $('launchStep3')],
    launchNote: $('launchNote'),

    successBot: $('successBot'),
    successLargeBadgeText: $('successLargeBadgeText'),
    botOpenLink: $('botOpenLink'),
    editConfigBtn: $('editConfigBtn'),

    manageDot: $('manageDot'),
    runState: $('runState'),
    runHint: $('runHint'),
    apiState: $('apiState'),
    apiHint: $('apiHint'),
    botState: $('botState'),
    botHint: $('botHint'),
    refreshBtn: $('refreshBtn'),
    restartBtn: $('restartBtn'),
    stopBtn: $('stopBtn'),
    logBox: $('logBox'),
  };

  const st = {
    savedToken: false,
    savedOwner: false,
    savedApi: false,
    skipLocalApi: false,
    cloudMode: false,
    tokenMasked: '',
    apiHashMasked: '',
    verifiedToken: '',
    botUsername: '',
    botName: '',
    activeStep: 1,
    editing: false,
    running: false,
    configured: false,
    largeReady: false,
    apiRunning: false,
    launching: false,
    busy: false,
  };

  let launchTimers = [];
  let launchPhase = 0;

  // ---------- Helpers ----------

  function showAlert(message, type) {
    if (!message) {
      els.alert.className = 'alert liquid-alert';
      els.alert.textContent = '';
      return;
    }
    els.alert.className = 'alert liquid-alert show alert-' + (type || 'info');
    els.alert.textContent = message;
  }

  function setLoading(button, isLoading) {
    if (!button) return;
    button.classList.toggle('loading', isLoading);
    button.disabled = isLoading;
  }

  function setPill(state, text) {
    els.statusPill.dataset.state = state;
    els.statusPillText.textContent = text;
  }

  async function copyText(text) {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      try {
        await navigator.clipboard.writeText(text);
        return;
      } catch (_) { /* fall through to legacy */ }
    }
    const ta = document.createElement('textarea');
    ta.value = text;
    ta.setAttribute('readonly', '');
    ta.style.position = 'fixed';
    ta.style.opacity = '0';
    document.body.appendChild(ta);
    ta.select();
    const ok = document.execCommand('copy');
    document.body.removeChild(ta);
    if (!ok) throw new Error('copy failed');
  }

  async function api(path, options) {
    const opts = Object.assign({ headers: {} }, options || {});
    opts.headers = Object.assign({ Accept: 'application/json' }, opts.headers || {});
    if (opts.body !== undefined) {
      opts.headers['Content-Type'] = 'application/json';
      opts.headers['X-Setup-Token'] = TOKEN_KEY;
      if (typeof opts.body !== 'string') opts.body = JSON.stringify(opts.body);
      opts.method = opts.method || 'POST';
    } else {
      opts.method = opts.method || 'GET';
    }

    let timer = null;
    if (opts.timeoutMs) {
      const ctrl = new AbortController();
      const ms = opts.timeoutMs;
      timer = setTimeout(() => ctrl.abort(), ms);
      opts.signal = ctrl.signal;
      delete opts.timeoutMs;
    }

    let res;
    try {
      res = await fetch(path, opts);
    } catch (err) {
      if (err && err.name === 'AbortError') {
        throw new Error('الطلب أخد وقت أطول من المتوقع. استنى شوية وجرب تاني.');
      }
      throw new Error('تعذر الاتصال بالصفحة المحلية. اتأكد إنها لسه شغالة وجرب تاني.');
    } finally {
      if (timer) clearTimeout(timer);
    }

    const text = await res.text();
    let data = {};
    try {
      data = text ? JSON.parse(text) : {};
    } catch (_) {
      throw new Error('رد الصفحة المحلية غير متوقع. اعمل تحديث للصفحة (F5) وجرب تاني.');
    }
    if (res.status === 403 && data && /جلسة|انتهت/.test(String(data.error || ''))) {
      setTimeout(() => window.location.reload(), 500);
      throw new Error('تم تحديث الصفحة تلقائياً... جرّب تاني بعد لحظة.');
    }
    if ((!res.ok || data.ok === false) && data.error) {
      const err = new Error(data.error);
      err.payload = data;
      throw err;
    }
    if (!res.ok) {
      throw new Error('حصل خطأ غير متوقع (' + res.status + ').');
    }
    return data;
  }

  // ---------- Validity ----------

  function tokenDone() {
    const value = els.token.value.trim();
    if (value) return st.verifiedToken === value;
    return st.savedToken;
  }

  function ownerDone() {
    return MULTI_ID_RE.test(els.ownerId.value.trim());
  }

  function apiDone() {
    if (st.skipLocalApi) return true;
    const id = els.apiId.value.trim();
    const hash = els.apiHash.value.trim();
    if (!API_ID_RE.test(id)) return false;
    if (API_HASH_RE.test(hash)) return true;
    return hash === '' && st.savedApi;
  }

  function allDone() {
    return tokenDone() && ownerDone() && apiDone();
  }

  function stepDone(step) {
    if (step === 1) return tokenDone();
    if (step === 2) return ownerDone();
    if (step === 3) return apiDone();
    return allDone() && st.running;
  }

  function stepUnlocked(step) {
    if (step === 1) return true;
    if (step === 2) return tokenDone();
    if (step === 3) return tokenDone() && ownerDone();
    return allDone();
  }

  function maxUnlocked() {
    if (allDone()) return 4;
    if (tokenDone() && ownerDone()) return 3;
    if (tokenDone()) return 2;
    return 1;
  }

  function firstIncomplete() {
    if (!tokenDone()) return 1;
    if (!ownerDone()) return 2;
    if (!apiDone()) return 3;
    return 4;
  }

  // ---------- Wizard view ----------

  function setActive(step) {
    const target = Math.max(1, Math.min(4, Number(step) || 1));
    st.activeStep = stepUnlocked(target) ? target : maxUnlocked();
    updateUI();
  }

  function openWizard(step) {
    st.editing = true;
    els.successView.hidden = true;
    els.wizard.hidden = false;
    const target = stepUnlocked(step) ? step : firstIncomplete();
    st.activeStep = stepUnlocked(target) ? target : maxUnlocked();
    updateUI();
  }

  function showWizard(step) {
    st.editing = false;
    els.successView.hidden = true;
    els.wizard.hidden = false;
    st.activeStep = stepUnlocked(step) ? step : maxUnlocked();
    updateUI();
  }

  function showSuccess() {
    st.editing = false;
    els.wizard.hidden = true;
    els.successView.hidden = false;
    els.successBot.textContent = st.botUsername ? '@' + st.botUsername : 'البوت جاهز';
    if (st.botUsername) {
      els.botOpenLink.href = 'https://t.me/' + st.botUsername;
    }
    setPill('ok', 'شغّال الآن');
    updateUI();
  }

  function advanceAfter(step) {
    if (step === 1) {
      if (ownerDone() && apiDone()) openWizard(4);
      else if (ownerDone()) openWizard(3);
      else openWizard(2);
    } else if (step === 2) {
      openWizard(apiDone() ? 4 : 3);
    } else if (step === 3) {
      openWizard(4);
    }
  }

  // ---------- Render ----------

  function updateUI() {
    if (st.running && !st.editing && !st.launching) {
      els.wizard.hidden = true;
      els.successView.hidden = false;
    }

    const done1 = tokenDone();
    const done2 = ownerDone();
    const done3 = apiDone();
    const done4 = allDone() && st.running;
    const doneMap = { 1: done1, 2: done2, 3: done3, 4: done4 };

    // stepper
    const frontier = st.running ? 4 : (allDone() ? 4 : (done1 && done2 ? 3 : (done1 ? 2 : 1)));
    els.stepperFill.style.width = ((frontier - 1) / 3 * 100) + '%';
    els.stepperItems.forEach((item) => {
      const n = Number(item.dataset.step);
      const unlocked = stepUnlocked(n);
      const current = n === st.activeStep && !(st.running && !st.editing);
      item.classList.toggle('is-done', doneMap[n] && !current);
      item.classList.toggle('is-current', current);
      item.classList.toggle('is-locked', !unlocked);
      item.disabled = !unlocked;
      item.setAttribute('aria-current', current ? 'step' : 'false');
    });

    // step cards
    for (let n = 1; n <= 4; n += 1) {
      const card = els.stepItems[n];
      if (!card) continue;
      const active = n === st.activeStep && !els.wizard.hidden;
      const unlocked = stepUnlocked(n);
      card.classList.toggle('is-active', active);
      card.classList.toggle('is-done', doneMap[n]);
      card.classList.toggle('is-locked', !unlocked);
      const head = card.querySelector('[data-step-head]');
      if (head) head.setAttribute('aria-expanded', active ? 'true' : 'false');
    }

    // summaries
    els.step1Summary.textContent = done1
      ? (st.botUsername ? '@' + st.botUsername : 'التوكن جاهز ✓')
      : 'عن طريق @BotFather';
    els.step2Summary.textContent = done2
      ? 'ID: ' + els.ownerId.value.trim()
      : 'عن طريق @userinfobot';
    els.step3Summary.textContent = st.skipLocalApi
      ? 'الوضع السحابي (20/50 ميجا مؤقتاً)'
      : (done3
        ? 'api_id: ' + els.apiId.value.trim()
        : 'مفاتيح مجانية من my.telegram.org');
    els.step4Summary.textContent = st.running
      ? 'البوت شغّال ✓'
      : (allDone() ? 'كل حاجة جاهزة — ضغطة واحدة' : 'كمّل الخطوات الأولى');

    // ready chips
    els.readyToken.classList.toggle('is-ready', done1);
    els.readyOwner.classList.toggle('is-ready', done2);
    els.readyApi.classList.toggle('is-ready', done3);

    // inline hints
    const tokenValue = els.token.value.trim();
    if (!tokenValue && st.savedToken) {
      els.tokenState.textContent = 'التوكن محفوظ ✓';
      els.tokenState.className = 'input-state ok';
    } else if (!tokenValue) {
      els.tokenState.textContent = '';
      els.tokenState.className = 'input-state';
    } else if (TOKEN_RE.test(tokenValue) && st.verifiedToken === tokenValue) {
      els.tokenState.textContent = '✓ التوكن متأكد' + (st.botUsername ? ' — @' + st.botUsername : '');
      els.tokenState.className = 'input-state ok';
    } else if (TOKEN_RE.test(tokenValue)) {
      els.tokenState.textContent = 'جاهز للتحقق';
      els.tokenState.className = 'input-state';
    } else {
      els.tokenState.textContent = 'شكل التوكن مش مكتمل';
      els.tokenState.className = 'input-state bad';
    }

    const ownerValue = els.ownerId.value.trim();
    if (!ownerValue) {
      els.ownerState.textContent = '';
      els.ownerState.className = 'input-state';
    } else if (ownerDone()) {
      els.ownerState.textContent = '✓ جاهز';
      els.ownerState.className = 'input-state ok';
    } else {
      els.ownerState.textContent = 'أرقام فقط (يمكن فصل عدة أرقام بفاصلة)';
      els.ownerState.className = 'input-state bad';
    }

    const idValue = els.apiId.value.trim();
    const hashValue = els.apiHash.value.trim();
    if (st.skipLocalApi) {
      els.apiInputState.textContent = '⚠️ الوضع السحابي المؤقت (20/50 ميجا)';
      els.apiInputState.className = 'input-state';
    } else if (done3) {
      els.apiInputState.textContent = '✓ المفاتيح جاهزة';
      els.apiInputState.className = 'input-state ok';
    } else if (idValue || hashValue) {
      els.apiInputState.textContent = !API_ID_RE.test(idValue) ? 'راجع api_id (أرقام)' : 'راجع api_hash (32 حرف/رقم)';
      els.apiInputState.className = 'input-state bad';
    } else {
      els.apiInputState.textContent = '';
      els.apiInputState.className = 'input-state';
    }

    // buttons
    els.verifyBtn.disabled = st.busy;
    els.ownerNextBtn.disabled = st.busy || !done2;
    els.apiNextBtn.disabled = st.busy || (st.skipLocalApi ? false : !done3);
    if (els.skipApiBtn) els.skipApiBtn.disabled = st.busy;
    els.saveAndStartBtn.disabled = st.busy || st.launching || !allDone();
    els.saveAndStartBtn.classList.toggle('loading', st.launching);
  }

  function renderLog(lines) {
    if (Array.isArray(lines) && lines.length) {
      els.logBox.textContent = lines.join('\n');
      els.logBox.scrollTop = els.logBox.scrollHeight;
    } else {
      els.logBox.textContent = 'مفيش سجل لسه.';
    }
  }

  // ---------- Status ----------

  function hydrateInputs(data) {
    if (!els.ownerId.value && data.owner_ids && data.owner_ids.length) {
      els.ownerId.value = data.owner_ids.map(String).join(', ');
    }
    if (!els.apiId.value && data.api_id) {
      els.apiId.value = String(data.api_id);
    }
    if (data.token_masked) {
      els.token.placeholder = data.token_masked;
      els.token.title = 'التوكن محفوظ — سيبه فاضي لو مش عايز تغيّره';
    }
    if (data.api_hash_masked) {
      els.apiHash.placeholder = data.api_hash_masked;
      els.apiHash.title = 'الـ api_hash محفوظ — سيبه فاضي لو مش عايز تغيّره';
    }
  }

  function applyStatus(data, options) {
    if (!data || data.ok === false) return;
    const opts = options || {};
    const initial = !!opts.initial;

    st.savedToken = !!data.token_valid;
    st.savedOwner = !!(data.owner_ids && data.owner_ids.length);
    st.savedApi = !!data.local_api_configured;
    st.cloudMode = !!data.cloud_mode;
    if (st.cloudMode && !st.editing) st.skipLocalApi = true;
    st.tokenMasked = data.token_masked || '';
    st.apiHashMasked = data.api_hash_masked || '';
    if (data.bot_username) {
      st.botUsername = data.bot_username;
      st.botName = data.bot_name || '';
    }
    st.running = !!data.running;
    st.configured = !!data.configured;
    st.largeReady = !!data.large_files_ready;
    st.apiRunning = !!data.local_api_running;

    hydrateInputs(data);

    // header pill
    if (st.running) {
      setPill('ok', 'شغّال الآن');
    } else if (st.configured) {
      setPill('warn', 'متوقف');
    } else {
      setPill('warn', 'بانتظار الإعداد');
    }

    // manage cards
    if (st.running) {
      els.runState.textContent = 'شغّال ومستعد ✓';
      els.runState.className = 'stat-value ok';
      els.runHint.textContent = st.botUsername
        ? 'افتح @' + st.botUsername + ' وابعت /start'
        : 'افتح البوت على تيليجرام وابعت /start';
      els.manageDot.dataset.state = 'ok';
    } else if (st.configured) {
      els.runState.textContent = 'متوقف';
      els.runState.className = 'stat-value warn';
      els.runHint.textContent = 'اضغط احفظ وشغّل البوت';
      els.manageDot.dataset.state = 'warn';
    } else {
      els.runState.textContent = 'لسه محتاج إعداد';
      els.runState.className = 'stat-value muted';
      els.runHint.textContent = 'كمّل الخطوات بالأعلى';
      els.manageDot.dataset.state = 'idle';
    }

    if (st.apiRunning) {
      els.apiState.textContent = 'شغّال ✓';
      els.apiState.className = 'stat-value ok';
      els.apiHint.textContent = 'الملفات الكبيرة مفعّلة';
    } else if (st.cloudMode || (st.skipLocalApi && !st.savedApi)) {
      els.apiState.textContent = 'وضع سحابي مؤقت';
      els.apiState.className = 'stat-value warn';
      els.apiHint.textContent = 'حد 20/50 ميجا — اضغط تعديل الإعدادات للتفعيل';
    } else if (st.savedApi) {
      els.apiState.textContent = 'جاهز';
      els.apiState.className = 'stat-value ok';
      els.apiHint.textContent = st.largeReady
        ? 'هيشتغل تلقائياً مع البوت'
        : 'هيتنزّل ويتشغل تلقائياً مع البوت';
    } else {
      els.apiState.textContent = 'مش متظبط';
      els.apiState.className = 'stat-value muted';
      els.apiHint.textContent = 'كمّل خطوة الملفات الكبيرة أو تخطَّ مؤقتاً';
    }

    if (els.successLargeBadgeText) {
      els.successLargeBadgeText.textContent = (st.savedApi || st.apiRunning)
        ? 'ملفات كبيرة مفعّلة (~2 جيجا)'
        : 'وضع سحابي مؤقت (20/50 ميجا)';
    }

    if (st.savedToken) {
      els.botState.textContent = st.botUsername ? '@' + st.botUsername : 'التوكن محفوظ';
      els.botState.className = 'stat-value ok';
      els.botState.dir = st.botUsername ? 'ltr' : 'rtl';
      els.botHint.textContent = st.savedOwner ? 'خاص بيك وحدك' : 'التوكن محفوظ';
    } else {
      els.botState.textContent = '—';
      els.botState.className = 'stat-value muted';
      els.botHint.textContent = 'التوكن مش محفوظ';
    }

    if (st.botUsername) {
      els.successBot.textContent = '@' + st.botUsername;
      els.botOpenLink.href = data.bot_url || ('https://t.me/' + st.botUsername);
    }

    const lines = (data.log_tail || []).slice();
    renderLog(lines.length ? lines : (data.bot_api_log_tail || []));

    // views
    if (initial) {
      if (st.running && st.configured) {
        showSuccess();
      } else {
        showWizard(firstIncomplete());
      }
    } else if (!opts.fromSave && !st.launching && !st.busy) {
      if (st.running && !st.editing) {
        showSuccess();
      } else if (!st.running && st.configured && !st.editing && !els.successView.hidden) {
        showWizard(4);
      } else {
        updateUI();
      }
    } else {
      updateUI();
    }
  }

  async function refreshStatus(quiet, initial) {
    try {
      const data = await api('/api/status', { method: 'GET', timeoutMs: 15000 });
      applyStatus(data, { initial: !!initial });
      return data;
    } catch (err) {
      if (!quiet) showAlert(err.message || 'تعذر قراءة الحالة.', 'error');
      setPill('bad', 'تعذر الاتصال');
      return null;
    }
  }

  // ---------- Steps actions ----------

  async function onVerify() {
    if (st.busy) return;
    const token = els.token.value.trim();
    if (!token) {
      if (st.savedToken) {
        advanceAfter(1);
        return;
      }
      showAlert('الصق التوكن الأول في الخطوة 1.', 'error');
      els.token.focus();
      return;
    }
    if (!TOKEN_RE.test(token)) {
      showAlert('شكل التوكن مش صحيح. انسخه كامل من @BotFather بالشكل: أرقام:حروف.', 'error');
      els.token.focus();
      return;
    }
    st.busy = true;
    setLoading(els.verifyBtn, true);
    showAlert('جاري التحقق من التوكن...', 'info');
    try {
      const res = await api('/api/verify', { body: { token }, timeoutMs: 30000 });
      st.verifiedToken = token;
      st.botUsername = res.bot.username;
      st.botName = res.bot.first_name || '';
      showAlert('التوكن سليم ✓ — @' + res.bot.username, 'success');
      advanceAfter(1);
    } catch (err) {
      st.verifiedToken = '';
      showAlert(err.message || 'التوكن مش صحيح. راجعه وجرب تاني.', 'error');
      updateUI();
    } finally {
      st.busy = false;
      setLoading(els.verifyBtn, false);
      updateUI();
    }
  }

  function onOwnerNext() {
    if (!ownerDone()) {
      showAlert('حط رقم الـ ID بتاعك (أرقام فقط) عشان البوت يشتغل ليك أنت بس.', 'error');
      els.ownerId.focus();
      return;
    }
    showAlert('', '');
    advanceAfter(2);
  }

  function onApiNext() {
    st.skipLocalApi = false;
    const id = els.apiId.value.trim();
    const hash = els.apiHash.value.trim();
    if (!API_ID_RE.test(id)) {
      showAlert('راجع الـ api_id: لازم يكون أرقام فقط من my.telegram.org.', 'error');
      els.apiId.focus();
      return;
    }
    if (!API_HASH_RE.test(hash) && !(hash === '' && st.savedApi)) {
      showAlert('راجع الـ api_hash: لازم يكون 32 حرف/رقم (hex) من my.telegram.org.', 'error');
      els.apiHash.focus();
      return;
    }
    showAlert('', '');
    advanceAfter(3);
  }

  function onSkipApi() {
    st.skipLocalApi = true;
    showAlert(
      'تم تخطي السيرفر المحلي مؤقتاً: البوت سيعمل بحدود تيليجرام السحابية (20 ميجا استقبال / 50 ميجا إرسال). يمكنك العودة وتفعيله في أي وقت.',
      'info'
    );
    advanceAfter(3);
  }

  // ---------- Launch ----------

  function clearLaunchTimers() {
    launchTimers.forEach((t) => clearTimeout(t));
    launchTimers = [];
  }

  function renderLaunch() {
    els.launchItems.forEach((item, index) => {
      if (!item) return;
      item.classList.remove('is-active', 'is-done', 'is-error');
      if (launchPhase === 3) {
        item.classList.add('is-done');
      } else if (index < launchPhase) {
        item.classList.add('is-done');
      } else if (index === launchPhase) {
        item.classList.add('is-active');
      }
    });
  }

  function setLaunchPhase(phase, error) {
    launchPhase = phase;
    renderLaunch();
    if (error && els.launchItems[Math.min(phase, 2)]) {
      els.launchItems[Math.min(phase, 2)].classList.add('is-error');
    }
  }

  async function onSaveAndStart() {
    if (st.busy || st.launching) return;
    if (!tokenDone()) {
      showAlert('كمّل خطوة التوكن الأول.', 'error');
      openWizard(1);
      return;
    }
    if (!ownerDone()) {
      showAlert('حط رقم الـ ID بتاعك في الخطوة 2.', 'error');
      openWizard(2);
      return;
    }
    if (!apiDone()) {
      showAlert('كمّل مفاتيح الملفات الكبيرة في الخطوة 3.', 'error');
      openWizard(3);
      return;
    }

    st.busy = true;
    st.launching = true;
    clearLaunchTimers();
    els.launchPanel.hidden = false;
    setLaunchPhase(0);
    showAlert('', '');
    updateUI();

    launchTimers.push(setTimeout(() => setLaunchPhase(1), 900));
    launchTimers.push(setTimeout(() => setLaunchPhase(2), 3600));

    const body = {
      token: els.token.value.trim(),
      owner_id: els.ownerId.value.trim(),
      api_id: st.skipLocalApi ? '' : els.apiId.value.trim(),
      api_hash: st.skipLocalApi ? '' : els.apiHash.value.trim(),
      skip_local_api: !!st.skipLocalApi,
      job_ttl_minutes: 60,
    };

    let succeeded = false;
    try {
      const res = await api('/api/save', { body, timeoutMs: 360000 });
      clearLaunchTimers();
      if (!res.ok) throw new Error(res.error || 'حصل خطأ أثناء الحفظ والتشغيل.');
      setLaunchPhase(3);
      st.savedToken = true;
      st.savedOwner = true;
      st.savedApi = !res.cloud_mode;
      st.cloudMode = !!res.cloud_mode;
      if (res.bot) {
        st.botUsername = res.bot.username;
        st.botName = res.bot.first_name || '';
      }
      els.token.value = '';
      els.apiHash.value = '';
      if (res.status) applyStatus(res.status, { fromSave: true });
      els.token.placeholder = st.tokenMasked || 'التوكن محفوظ';
      await refreshStatus(true);
      st.launching = false;
      st.busy = false;
      succeeded = true;
      showSuccess();
    } catch (err) {
      clearLaunchTimers();
      setLaunchPhase(launchPhase, true);
      const payload = err && err.payload ? err.payload : {};
      const tail = payload.log_tail && payload.log_tail.length
        ? '\nآخر سطر في السجل: ' + payload.log_tail[payload.log_tail.length - 1]
        : '';
      showAlert((err.message || 'حصل خطأ أثناء الحفظ أو التشغيل.') + tail, 'error');
      if (payload.log_tail) renderLog(payload.log_tail);
    } finally {
      if (!succeeded) {
        st.launching = false;
        st.busy = false;
      }
      updateUI();
    }
  }

  // ---------- Manage actions ----------

  async function onRestart() {
    if (st.busy) return;
    st.busy = true;
    setLoading(els.restartBtn, true);
    showAlert('جاري إعادة تشغيل البوت...', 'info');
    try {
      const res = await api('/api/restart', { body: {}, timeoutMs: 60000 });
      if (res.status) applyStatus(res.status);
      if (res.ok) {
        showAlert('تمت إعادة تشغيل البوت ✓', 'success');
        await refreshStatus(true);
      } else {
        showAlert(res.error || 'تعذر إعادة التشغيل.', 'error');
      }
    } catch (err) {
      showAlert(err.message || 'تعذر إعادة التشغيل.', 'error');
    } finally {
      st.busy = false;
      setLoading(els.restartBtn, false);
      updateUI();
    }
  }

  async function onStop() {
    if (st.busy) return;
    st.busy = true;
    setLoading(els.stopBtn, true);
    showAlert('جاري إيقاف البوت...', 'info');
    try {
      const res = await api('/api/stop', { body: {}, timeoutMs: 30000 });
      if (res.status) applyStatus(res.status);
      st.editing = false;
      showAlert('تم إيقاف البوت. تقدر تشغله تاني في أي وقت.', 'info');
      await refreshStatus(true);
      if (!st.running) showWizard(allDone() ? 4 : firstIncomplete());
    } catch (err) {
      showAlert(err.message || 'تعذر إيقاف البوت.', 'error');
    } finally {
      st.busy = false;
      setLoading(els.stopBtn, false);
      updateUI();
    }
  }

  // ---------- Bindings ----------

  function bindCopyButtons() {
    document.querySelectorAll('.copy-btn').forEach((btn) => {
      const label = btn.querySelector('.copy-label');
      const originalText = label ? label.textContent : '';
      btn.addEventListener('click', async () => {
        const text = btn.dataset.copy || '';
        try {
          await copyText(text);
          btn.classList.add('copied');
          if (label) label.textContent = '✓ تم النسخ';
          setTimeout(() => {
            btn.classList.remove('copied');
            if (label) label.textContent = originalText;
          }, 1800);
        } catch (_) {
          showAlert('تعذر النسخ تلقائياً. انسخ الأمر يدوياً: ' + text, 'info');
        }
      });
    });
  }

  function bindPointerGlow() {
    document.querySelectorAll('.step').forEach((card) => {
      card.addEventListener('pointermove', (event) => {
        const rect = card.getBoundingClientRect();
        card.style.setProperty('--mx', (event.clientX - rect.left) + 'px');
        card.style.setProperty('--my', (event.clientY - rect.top) + 'px');
      });
    });
  }

  function bind() {
    els.toggleToken.addEventListener('click', () => {
      const hidden = els.token.type === 'password';
      els.token.type = hidden ? 'text' : 'password';
      els.toggleToken.textContent = hidden ? 'إخفاء' : 'إظهار';
    });

    els.verifyBtn.addEventListener('click', onVerify);
    els.ownerNextBtn.addEventListener('click', onOwnerNext);
    els.apiNextBtn.addEventListener('click', onApiNext);
    if (els.skipApiBtn) els.skipApiBtn.addEventListener('click', onSkipApi);
    els.saveAndStartBtn.addEventListener('click', onSaveAndStart);

    els.token.addEventListener('input', updateUI);
    els.ownerId.addEventListener('input', updateUI);
    els.apiId.addEventListener('input', updateUI);
    els.apiHash.addEventListener('input', updateUI);

    els.token.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); onVerify(); } });
    els.ownerId.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); onOwnerNext(); } });
    els.apiId.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); onApiNext(); } });
    els.apiHash.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); onApiNext(); } });

    els.stepHeads.forEach((head) => {
      head.addEventListener('click', () => {
        const step = Number(head.dataset.stepHead);
        if (!stepUnlocked(step)) return;
        openWizard(step);
      });
    });

    els.stepperItems.forEach((item) => {
      item.addEventListener('click', () => {
        const step = Number(item.dataset.step);
        if (!stepUnlocked(step)) return;
        openWizard(step);
      });
    });

    els.editConfigBtn.addEventListener('click', () => {
      openWizard(1);
      showAlert('', '');
    });

    els.refreshBtn.addEventListener('click', () => {
      showAlert('', '');
      refreshStatus(false);
    });
    els.restartBtn.addEventListener('click', onRestart);
    els.stopBtn.addEventListener('click', onStop);

    bindCopyButtons();
    bindPointerGlow();
  }

  bind();
  updateUI();
  refreshStatus(true, true);
  setInterval(() => {
    if (!document.hidden && !st.busy && !st.launching) refreshStatus(true, false);
  }, 8000);
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden && !st.busy && !st.launching) refreshStatus(true, false);
  });
})();
