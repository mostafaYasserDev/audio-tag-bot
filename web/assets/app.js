(() => {
  'use strict';

  const TOKEN_KEY = window.SETUP_TOKEN || '';
  const $ = (id) => document.getElementById(id);

  const els = {
    form: $('setupForm'),
    token: $('token'),
    ownerId: $('ownerId'),
    maxDownload: $('maxDownload'),
    maxUpload: $('maxUpload'),
    ttl: $('ttl'),
    toggleToken: $('toggleToken'),
    verifyBtn: $('verifyBtn'),
    saveBtn: $('saveBtn'),
    refreshBtn: $('refreshBtn'),
    restartBtn: $('restartBtn'),
    stopBtn: $('stopBtn'),
    alert: $('alert'),
    statusPill: $('statusPill'),
    statusPillText: $('statusPillText'),
    runState: $('runState'),
    autoState: $('autoState'),
    ffmpegState: $('ffmpegState'),
    botCardTitle: $('botCardTitle'),
    botCardSub: $('botCardSub'),
    botOpenLink: $('botOpenLink'),
    logBox: $('logBox'),
  };

  let hasSavedToken = false;
  let busy = false;

  function showAlert(message, type) {
    if (!message) {
      els.alert.className = 'alert';
      els.alert.textContent = '';
      return;
    }
    els.alert.className = 'alert show alert-' + (type || 'info');
    els.alert.textContent = message;
  }

  function setBusy(button, isBusy) {
    if (!button) return;
    button.disabled = isBusy;
    button.classList.toggle('loading', isBusy);
  }

  function setAllBusy(isBusy) {
    busy = isBusy;
    [els.verifyBtn, els.saveBtn, els.refreshBtn, els.restartBtn, els.stopBtn].forEach((btn) => {
      if (btn) btn.disabled = isBusy;
    });
  }

  async function api(path, options) {
    const opts = Object.assign({ headers: {} }, options || {});
    opts.headers = Object.assign({ 'Accept': 'application/json' }, opts.headers || {});
    if (opts.body !== undefined) {
      opts.headers['Content-Type'] = 'application/json';
      opts.headers['X-Setup-Token'] = TOKEN_KEY;
      if (typeof opts.body !== 'string') opts.body = JSON.stringify(opts.body);
      opts.method = opts.method || 'POST';
    }
    const res = await fetch(path, opts);
    const text = await res.text();
    let data = {};
    try { data = text ? JSON.parse(text) : {}; } catch (_) {
      throw new Error('الصفحة المحلية ردّت رد مش مفهوم. جرّب تعمل تحديث للصفحة.');
    }
    if (!res.ok && data && data.error) {
      const err = new Error(data.error);
      err.payload = data;
      throw err;
    }
    return data;
  }

  function setPill(state, text) {
    els.statusPill.dataset.state = state;
    els.statusPillText.textContent = text;
  }

  function renderLog(lines) {
    if (Array.isArray(lines) && lines.length) {
      els.logBox.textContent = lines.join('\n');
      els.logBox.scrollTop = els.logBox.scrollHeight;
    } else {
      els.logBox.textContent = 'مفيش سجل لسه.';
    }
  }

  function renderStatus(data) {
    if (!data || data.ok === false) return;

    hasSavedToken = !!data.token_valid;

    if (!els.token.value && data.token_masked) {
      els.token.placeholder = 'متسجّل: ' + data.token_masked + ' (سيبه فاضي لو مش عايز تغيّره)';
    }
    if (!els.ownerId.value && data.owner_ids && data.owner_ids.length) {
      els.ownerId.value = String(data.owner_ids[0]);
    }
    if (data.max_download_mb !== undefined && data.max_download_mb !== null) els.maxDownload.value = data.max_download_mb;
    if (data.max_upload_mb !== undefined && data.max_upload_mb !== null) els.maxUpload.value = data.max_upload_mb;
    if (data.job_ttl_minutes) els.ttl.value = data.job_ttl_minutes;

    if (data.bot_username) {
      els.botCardTitle.textContent = (data.bot_name ? data.bot_name + ' ' : '') + '(@' + data.bot_username + ')';
      els.botCardSub.textContent = 'البوت متصل بالتوكن ده. افتحه على تيليجرام وابعت /start ثم ملف صوتي.';
      els.botOpenLink.textContent = 'افتح البوت على تيليجرام';
      els.botOpenLink.href = data.bot_url || ('https://t.me/' + data.bot_username);
    } else if (data.token_valid) {
      els.botCardTitle.textContent = 'التوكن محفوظ';
      els.botCardSub.textContent = 'التوكن متحفظ. اضغط "احفظ وشغّل البوت" أو "تحديث الحالة" عشان نجيب اسم البوت.';
      els.botOpenLink.textContent = 'افتح BotFather';
      els.botOpenLink.href = 'https://t.me/BotFather';
    }

    if (data.running) {
      setPill('ok', 'شغّال');
      els.runState.textContent = 'شغّال دلوقتي ✅';
      els.runState.className = 'status-value ok';
    } else if (data.configured) {
      setPill('warn', 'متوقّف');
      els.runState.textContent = 'متوقّف';
      els.runState.className = 'status-value bad';
    } else {
      setPill('warn', 'لسه محتاج إعداد');
      els.runState.textContent = 'لسه ما اتظبطش';
      els.runState.className = 'status-value muted';
    }

    if (data.autostart) {
      els.autoState.textContent = data.service_label || 'مفعّل';
      els.autoState.className = 'status-value ok';
    } else {
      els.autoState.textContent = data.configured ? 'مؤقت (هيشتغل لحد ما تقفل الجهاز)' : 'هيتفعل بعد أول تشغيل';
      els.autoState.className = 'status-value muted';
    }

    if (data.ffmpeg && data.ffmpeg.ok) {
      const detail = String(data.ffmpeg.detail || 'جاهز');
      els.ffmpegState.textContent = detail.length > 52 ? ('جاهز ✅ (' + detail.slice(0, 52) + '…)') : ('جاهز ✅');
      els.ffmpegState.title = detail;
      els.ffmpegState.className = 'status-value ok';
    } else {
      els.ffmpegState.textContent = (data.ffmpeg && data.ffmpeg.error) ? ('مشكلة: ' + data.ffmpeg.error) : 'مش جاهز';
      els.ffmpegState.className = 'status-value bad';
    }

    renderLog(data.log_tail);
  }

  async function refreshStatus(quiet) {
    try {
      const data = await api('/api/status', { method: 'GET' });
      renderStatus(data);
      if (!quiet && data.configured && data.running) {
        showAlert('البوت شغّال وجاهز. افتحه على تيليجرام وابعت ملف صوتي.', 'success');
      }
      return data;
    } catch (err) {
      if (!quiet) showAlert(err.message || 'تعذر قراءة الحالة.', 'error');
      setPill('bad', 'تعذر الاتصال');
      return null;
    }
  }

  function readForm() {
    const num = (el, fallback) => {
      const v = String(el.value ?? '').trim();
      if (v === '') return fallback;
      const n = Number(v);
      return Number.isFinite(n) ? n : fallback;
    };
    return {
      token: els.token.value.trim(),
      owner_id: els.ownerId.value.trim(),
      max_download_mb: num(els.maxDownload, 0),
      max_upload_mb: num(els.maxUpload, 0),
      job_ttl_minutes: num(els.ttl, 60),
    };
  }

  function validateForm(requireToken) {
    const data = readForm();
    if (requireToken && !data.token && !hasSavedToken) {
      throw new Error('حط توكن البوت الأول (من @BotFather).');
    }
    if (!data.owner_id) {
      throw new Error('حط الـ ID بتاعك عشان البوت يشتغل ليك أنت بس.');
    }
    if (!/^\d{4,20}$/.test(data.owner_id)) {
      throw new Error('الـ ID لازم يكون أرقام فقط. تقدر تجيبه من @userinfobot.');
    }
    return data;
  }

  async function onVerify() {
    if (busy) return;
    try {
      const data = readForm();
      if (!data.token) throw new Error('اكتب التوكن الأول عشان أتحقق منه.');
      setBusy(els.verifyBtn, true);
      setAllBusy(true);
      showAlert('جاري التحقق من التوكن مع تيليجرام...', 'info');
      const res = await api('/api/verify', { body: { token: data.token } });
      if (res.ok && res.bot) {
        showAlert('تمام ✅ التوكن شغال. اسم البوت: @' + res.bot.username + (res.bot.first_name ? ' (' + res.bot.first_name + ')' : '') + '. دلوقتي احفظ وشغّل.', 'success');
        els.botCardTitle.textContent = (res.bot.first_name ? res.bot.first_name + ' ' : '') + '(@' + res.bot.username + ')';
        els.botCardSub.textContent = 'التوكن صحيح. اضغط "احفظ وشغّل البوت" عشان يبدأ يشتغل ليك.';
        els.botOpenLink.textContent = 'افتح البوت على تيليجرام';
        els.botOpenLink.href = 'https://t.me/' + res.bot.username;
      } else {
        showAlert(res.error || 'التوكن مش صحيح.', 'error');
      }
    } catch (err) {
      showAlert(err.message || 'حصل خطأ أثناء التحقق.', 'error');
    } finally {
      setBusy(els.verifyBtn, false);
      setAllBusy(false);
    }
  }

  async function onSave(e) {
    e.preventDefault();
    if (busy) return;
    try {
      const data = validateForm(true);
      setBusy(els.saveBtn, true);
      setAllBusy(true);
      showAlert('جاري حفظ الإعدادات وتشغيل البوت... ثواني.', 'info');
      const res = await api('/api/save', { body: data });
      if (res.status) renderStatus(res.status);
      if (res.ok) {
        hasSavedToken = true;
        els.token.value = '';
        els.token.placeholder = 'التوكن محفوظ (سيبه فاضي لو مش عايز تغيّره)';
        showAlert('تم ✅ البوت اتحفظ واشتغل. افتحه على تيليجرام وابعت /start وجرب تبعت ملف صوتي.', 'success');
        await refreshStatus(true);
      } else {
        const tail = (res.log_tail && res.log_tail.length) ? ('\nآخر سطر في السجل: ' + res.log_tail[res.log_tail.length - 1]) : '';
        showAlert((res.error || 'حصل خطأ أثناء الحفظ/التشغيل.') + tail, 'error');
        renderLog(res.log_tail);
      }
    } catch (err) {
      showAlert(err.message || 'حصل خطأ.', 'error');
      if (err.payload && err.payload.log_tail) renderLog(err.payload.log_tail);
    } finally {
      setBusy(els.saveBtn, false);
      setAllBusy(false);
    }
  }

  async function onRestart() {
    if (busy) return;
    try {
      setBusy(els.restartBtn, true);
      setAllBusy(true);
      showAlert('جاري إعادة تشغيل البوت...', 'info');
      const res = await api('/api/restart', { body: {} });
      if (res.status) renderStatus(res.status);
      if (res.ok) {
        showAlert('تمت إعادة تشغيل البوت ✅', 'success');
        await refreshStatus(true);
      } else {
        showAlert(res.error || 'تعذر إعادة التشغيل.', 'error');
      }
    } catch (err) {
      showAlert(err.message || 'تعذر إعادة التشغيل.', 'error');
    } finally {
      setBusy(els.restartBtn, false);
      setAllBusy(false);
    }
  }

  async function onStop() {
    if (busy) return;
    try {
      setBusy(els.stopBtn, true);
      setAllBusy(true);
      showAlert('جاري إيقاف البوت...', 'info');
      const res = await api('/api/stop', { body: {} });
      if (res.status) renderStatus(res.status);
      showAlert('تم إيقاف البوت. تقدر تشغّله تاني في أي وقت.', 'info');
      await refreshStatus(true);
    } catch (err) {
      showAlert(err.message || 'تعذر إيقاف البوت.', 'error');
    } finally {
      setBusy(els.stopBtn, false);
      setAllBusy(false);
    }
  }

  function bind() {
    els.toggleToken.addEventListener('click', () => {
      const hidden = els.token.type === 'password';
      els.token.type = hidden ? 'text' : 'password';
      els.toggleToken.textContent = hidden ? 'إخفاء' : 'إظهار';
    });
    els.verifyBtn.addEventListener('click', onVerify);
    els.form.addEventListener('submit', onSave);
    els.refreshBtn.addEventListener('click', () => { showAlert('', ''); refreshStatus(false); });
    els.restartBtn.addEventListener('click', onRestart);
    els.stopBtn.addEventListener('click', onStop);
  }

  bind();
  refreshStatus(true);
  // تحديث الحالة كل 10 ثواني لو الصفحة مفتوحة.
  setInterval(() => { if (!busy) refreshStatus(true); }, 10000);
})();
