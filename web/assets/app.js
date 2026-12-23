(() => {
  'use strict';

  const TOKEN_KEY = window.SETUP_TOKEN || '';
  const $ = (id) => document.getElementById(id);

  const els = {
    token: $('token'),
    ownerId: $('ownerId'),
    toggleToken: $('toggleToken'),
    verifyBtn: $('verifyBtn'),
    saveAndStartBtn: $('saveAndStartBtn'),
    refreshBtn: $('refreshBtn'),
    restartBtn: $('restartBtn'),
    stopBtn: $('stopBtn'),
    alert: $('alert'),
    statusPill: $('statusPill'),
    statusPillText: $('statusPillText'),
    runState: $('runState'),
    runHint: $('runHint'),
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
    [els.verifyBtn, els.saveAndStartBtn, els.refreshBtn, els.restartBtn, els.stopBtn].forEach((btn) => {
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
    } else {
      opts.method = opts.method || 'GET';
    }
    const res = await fetch(path, opts);
    const text = await res.text();
    let data = {};
    try { data = text ? JSON.parse(text) : {}; } catch (_) {
      throw new Error('الصفحة المحلية ردّت رد غير متوقع. جرب تحديث الصفحة (F5).');
    }
    if (res.status === 403 && data && /جلسة|انتهت/.test(String(data.error || ''))) {
      setTimeout(() => window.location.reload(), 600);
      throw new Error('تم تحديث الجلسة تلقائياً... جرّب تاني بعد لحظة.');
    }
    if (!res.ok && data && data.error) {
      const err = new Error(data.error);
      err.payload = data;
      throw err;
    }
    if (data && data.ok === false && data.error) {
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

    if (data.bot_username) {
      els.botCardTitle.textContent = (data.bot_name ? data.bot_name + ' ' : '') + '(@' + data.bot_username + ')';
      els.botCardSub.textContent = 'البوت جاهز تماماً. افتحه على تيليجرام وابعت /start ثم أي ملف صوتي كبير.';
      els.botOpenLink.textContent = 'فتح البوت على تيليجرام';
      els.botOpenLink.href = data.bot_url || ('https://t.me/' + data.bot_username);
    } else if (data.token_valid) {
      els.botCardTitle.textContent = 'التوكن محفوظ';
      els.botCardSub.textContent = 'اضغط "احفظ وتشغيل البوت" لتفعيل البوت.';
      els.botOpenLink.textContent = 'افتح BotFather';
      els.botOpenLink.href = 'https://t.me/BotFather';
    }

    if (data.running) {
      setPill('ok', 'شغّال الآن');
      els.runState.textContent = 'شغّال ومستعد ✅';
      els.runState.className = 'status-value ok';
      els.runHint.textContent = data.bot_username
        ? 'افتح البوت على تيليجرام وابعت /start ثم أي ملف صوتي ضخم.'
        : 'البوت شغال. افتحه من تيليجرام وابعت /start.';
    } else if (data.configured) {
      setPill('warn', 'متوقّف');
      els.runState.textContent = 'متوقّف';
      els.runState.className = 'status-value bad';
      els.runHint.textContent = 'اضغط "احفظ وتشغيل البوت" أو "إعادة تشغيل".';
    } else {
      setPill('warn', 'في انتظار الإعداد');
      els.runState.textContent = 'غير مُعدّ';
      els.runState.className = 'status-value muted';
      els.runHint.textContent = 'اتبع الخطوات بالأعلى وأدخل التوكن والـ ID.';
    }

    renderLog(data.log_tail);
  }

  async function refreshStatus(quiet) {
    try {
      const data = await api('/api/status', { method: 'GET' });
      renderStatus(data);
      return data;
    } catch (err) {
      if (!quiet) showAlert(err.message || 'تعذر قراءة الحالة.', 'error');
      setPill('bad', 'تعذر الاتصال');
      return null;
    }
  }

  function readForm() {
    return {
      token: els.token.value.trim(),
      owner_id: els.ownerId.value.trim(),
      max_download_mb: 0,
      max_upload_mb: 0,
      job_ttl_minutes: 60,
    };
  }

  function validateForm(requireToken) {
    const data = readForm();
    if (requireToken && !data.token && !hasSavedToken) {
      throw new Error('يرجى إدخال توكن البوت في الخطوة 1 أولاً.');
    }
    if (!data.owner_id) {
      throw new Error('يرجى إدخال رقم الـ ID الخاص بك في الخطوة 2.');
    }
    if (!/^\d{4,20}$/.test(data.owner_id)) {
      throw new Error('رقم الـ ID يجب أن يكون أرقام صحيحة فقط.');
    }
    return data;
  }

  async function onVerify() {
    if (busy) return;
    try {
      const data = readForm();
      if (!data.token) throw new Error('اكتب التوكن في الخطوة 1 أولاً.');
      setBusy(els.verifyBtn, true);
      setAllBusy(true);
      showAlert('جاري التحقق من التوكن مع تيليجرام...', 'info');
      const res = await api('/api/verify', { body: { token: data.token } });
      if (res.ok && res.bot) {
        showAlert('✅ التوكن سليم! اسم البوت: @' + res.bot.username + '. انتقل للخطوة 2 و3.', 'success');
        els.botCardTitle.textContent = (res.bot.first_name ? res.bot.first_name + ' ' : '') + '(@' + res.bot.username + ')';
        els.botCardSub.textContent = 'التوكن صحيح. أكمل الخطوات واحفظ.';
        els.botOpenLink.textContent = 'فتح البوت';
        els.botOpenLink.href = 'https://t.me/' + res.bot.username;
      } else {
        showAlert(res.error || 'التوكن غير صحيح.', 'error');
      }
    } catch (err) {
      showAlert(err.message || 'حصل خطأ أثناء التحقق.', 'error');
    } finally {
      setBusy(els.verifyBtn, false);
      setAllBusy(false);
    }
  }

  async function onSaveAndStart() {
    if (busy) return;
    try {
      const data = validateForm(true);
      setBusy(els.saveAndStartBtn, true);
      setAllBusy(true);
      showAlert('جاري الحفظ وتشغيل البوت للملفات الكبيرة... ثواني.', 'info');
      const res = await api('/api/save', { body: data });
      if (res.status) renderStatus(res.status);
      if (res.ok) {
        hasSavedToken = true;
        els.token.value = '';
        els.token.placeholder = 'التوكن محفوظ (سيبه فاضي لو مش عايز تغيّره)';
        showAlert('🎉 تم حفظ الإعدادات وتشغيل البوت بنجاح! افتحه الآن على تيليجرام وابعت /start ثم أي ملف صوتي ضخم.', 'success');
        await refreshStatus(true);
      } else {
        const tail = (res.log_tail && res.log_tail.length) ? ('\nآخر سطر في السجل: ' + res.log_tail[res.log_tail.length - 1]) : '';
        showAlert((res.error || 'حصل خطأ أثناء الحفظ أو التشغيل.') + tail, 'error');
        renderLog(res.log_tail);
      }
    } catch (err) {
      showAlert(err.message || 'حصل خطأ.', 'error');
      if (err.payload && err.payload.log_tail) renderLog(err.payload.log_tail);
    } finally {
      setBusy(els.saveAndStartBtn, false);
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
        showAlert('تمت إعادة تشغيل البوت بنجاح ✅', 'success');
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
      showAlert('تم إيقاف البوت.', 'info');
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
    els.saveAndStartBtn.addEventListener('click', onSaveAndStart);
    els.refreshBtn.addEventListener('click', () => { showAlert('', ''); refreshStatus(false); });
    els.restartBtn.addEventListener('click', onRestart);
    els.stopBtn.addEventListener('click', onStop);
  }

  bind();
  refreshStatus(true);
  setInterval(() => { if (!busy) refreshStatus(true); }, 10000);
})();
