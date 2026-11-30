(() => {
  'use strict';
  const csrfToken = document.querySelector('meta[name="csrf-token"]')?.content || '';
  const $ = (id) => document.getElementById(id);
  const state = { busy: false, recognition: null, listening: false };

  const languageMap = {
    'English': 'en-IN',
    'ಕನ್ನಡ (Kannada)': 'kn-IN',
    'हिन्दी (Hindi)': 'hi-IN',
    'தமிழ் (Tamil)': 'ta-IN',
    'తెలుగు (Telugu)': 'te-IN',
    'മലയാളം (Malayalam)': 'ml-IN',
    'मराठी (Marathi)': 'mr-IN',
    'বাংলা (Bengali)': 'bn-IN'
  };
  const speechRecognitionMap = {
    'English': 'en-IN', 'ಕನ್ನಡ (Kannada)': 'kn-IN', 'हिन्दी (Hindi)': 'hi-IN',
    'தமிழ் (Tamil)': 'ta-IN', 'తెలుగు (Telugu)': 'te-IN', 'മലയാളം (Malayalam)': 'ml-IN',
    'मराठी (Marathi)': 'mr-IN', 'বাংলা (Bengali)': 'bn-IN'
  };

  async function api(url, options = {}) {
    const headers = new Headers(options.headers || {});
    headers.set('X-CSRF-Token', csrfToken);
    if (options.body && !(options.body instanceof FormData)) headers.set('Content-Type', 'application/json');
    const response = await fetch(url, { ...options, headers, credentials: 'same-origin' });
    let payload;
    try { payload = await response.json(); } catch { throw new Error(`Server returned an unreadable response (${response.status}).`); }
    if (!response.ok || payload.ok === false) throw new Error(payload.error || `Request failed (${response.status}).`);
    return payload;
  }

  function setFeedback(id, message, type = '') {
    const element = $(id);
    element.textContent = message || '';
    element.className = `feedback ${type}`.trim();
  }

  function setBusy(busy) {
    state.busy = busy;
    $('sendButton').disabled = busy;
    $('scanButton').disabled = busy;
    $('sendButton').querySelector('span').textContent = busy ? 'Working…' : 'Send';
  }

  function escapeText(value) { return String(value ?? ''); }

  function renderDocuments(documents) {
    $('documentCount').textContent = String(documents.length);
    const list = $('documentList');
    list.replaceChildren();
    if (!documents.length) {
      const empty = document.createElement('p');
      empty.className = 'empty-state';
      empty.textContent = 'No documents added yet. Scan a website or upload a notice to begin.';
      list.append(empty);
      return;
    }
    for (const doc of documents) {
      const item = document.createElement('div'); item.className = 'document-item';
      const type = document.createElement('span'); type.className = 'file-type';
      type.textContent = doc.kind?.includes('pdf') ? 'PDF' : doc.kind === 'image' ? 'IMG' : 'WEB';
      const meta = document.createElement('div'); meta.className = 'document-meta';
      const title = document.createElement('strong'); title.textContent = escapeText(doc.title);
      const source = document.createElement('small'); source.textContent = escapeText(doc.source);
      meta.append(title, source); item.append(type, meta); list.append(item);
    }
  }

  async function refreshDocuments() {
    try { const result = await api('/api/documents'); renderDocuments(result.documents || []); }
    catch (error) { setFeedback('uploadFeedback', error.message, 'error'); }
  }

  function makeMessage(role, text, withSpeech = false) {
    const message = document.createElement('div'); message.className = `message ${role}`;
    const label = document.createElement('div'); label.className = 'message-label'; label.textContent = role === 'user' ? 'YOU' : 'NAMMANOTICE';
    const bubble = document.createElement('div'); bubble.className = 'message-bubble'; bubble.textContent = text;
    message.append(label, bubble);
    if (role === 'assistant' && withSpeech) {
      const actions = document.createElement('div'); actions.className = 'message-actions';
      const speak = document.createElement('button'); speak.className = 'mini-action'; speak.type = 'button'; speak.textContent = '▶ Speak';
      speak.addEventListener('click', () => speakText(text));
      const stop = document.createElement('button'); stop.className = 'mini-action'; stop.type = 'button'; stop.textContent = '■ Stop';
      stop.addEventListener('click', stopSpeaking);
      actions.append(speak, stop); message.append(actions);
    }
    $('chatMessages').append(message);
    $('chatMessages').scrollTop = $('chatMessages').scrollHeight;
  }

  function showTyping(show) {
    const existing = $('typingMessage');
    if (show && !existing) {
      const item = document.createElement('div'); item.id = 'typingMessage'; item.className = 'typing-indicator'; item.textContent = 'NammaNotice is checking the documents…';
      $('chatMessages').append(item); $('chatMessages').scrollTop = $('chatMessages').scrollHeight;
    } else if (!show && existing) existing.remove();
  }

  function languageName() { return $('languageSelect').value; }

  async function sendQuestion(question) {
    const clean = question.trim();
    if (!clean || state.busy) return;
    $('chatError').style.display = 'none';
    makeMessage('user', clean);
    $('messageInput').value = '';
    updateCharacterCount();
    setBusy(true); showTyping(true);
    try {
      const result = await api('/api/chat', { method: 'POST', body: JSON.stringify({ message: clean, language: languageName() }) });
      showTyping(false);
      makeMessage('assistant', result.answer || 'No answer was returned.', true);
    } catch (error) {
      showTyping(false);
      $('chatError').textContent = error.message;
      $('chatError').style.display = 'block';
    } finally { setBusy(false); }
  }

  async function scanWebsite() {
    const url = $('collegeUrl').value.trim();
    if (!url) { setFeedback('scanFeedback', 'Enter your college website URL.', 'error'); $('collegeUrl').focus(); return; }
    setFeedback('scanFeedback', 'Scanning public pages and checking for linked PDFs…');
    $('scanButton').disabled = true;
    try {
      const result = await api('/api/scan', { method: 'POST', body: JSON.stringify({ url }) });
      const warnings = (result.warnings || []).slice(0, 3).join('\n');
      setFeedback('scanFeedback', `${result.message}${warnings ? `\n${warnings}` : ''}`, result.documents?.length ? 'success' : '');
      await refreshDocuments();
    } catch (error) { setFeedback('scanFeedback', error.message, 'error'); }
    finally { $('scanButton').disabled = false; }
  }

  async function uploadFile(file) {
    if (!file) return;
    const formData = new FormData(); formData.append('file', file);
    setFeedback('uploadFeedback', `Uploading ${file.name}…`);
    try {
      const result = await api('/api/upload', { method: 'POST', body: formData });
      setFeedback('uploadFeedback', result.message, 'success');
      await refreshDocuments();
    } catch (error) { setFeedback('uploadFeedback', error.message, 'error'); }
    finally { $('fileInput').value = ''; }
  }

  function stopSpeaking() { if ('speechSynthesis' in window) window.speechSynthesis.cancel(); }
  function speakText(text) {
    if (!('speechSynthesis' in window)) {
      $('chatError').textContent = 'Text-to-speech is not supported in this browser. Try a supported browser or device voice.';
      $('chatError').style.display = 'block'; return;
    }
    stopSpeaking();
    const utterance = new SpeechSynthesisUtterance(text);
    utterance.lang = languageMap[languageName()] || 'en-IN';
    utterance.rate = 0.96;
    window.speechSynthesis.speak(utterance);
  }

  function setupBrowserDictation() {
    const SpeechRecognition = window.SpeechRecognition || window.webkitSpeechRecognition;
    if (!SpeechRecognition) {
      $('dictateButton').addEventListener('click', () => {
        $('chatError').textContent = 'Browser voice typing is not available here. You can still use Wispr Flow to dictate into the question box.';
        $('chatError').style.display = 'block';
      });
      return;
    }
    const recognition = new SpeechRecognition();
    recognition.interimResults = true; recognition.continuous = false;
    recognition.onresult = (event) => {
      let transcript = '';
      for (let i = event.resultIndex; i < event.results.length; i++) transcript += event.results[i][0].transcript;
      $('messageInput').value = transcript;
      updateCharacterCount();
    };
    recognition.onerror = (event) => {
      $('chatError').textContent = `Voice typing error: ${event.error}. You can also use Wispr Flow.`;
      $('chatError').style.display = 'block';
    };
    recognition.onend = () => { state.listening = false; $('dictateButton').classList.remove('listening'); $('dictateButton').textContent = '🎙 Voice typing'; };
    state.recognition = recognition;
    $('dictateButton').addEventListener('click', () => {
      $('chatError').style.display = 'none';
      if (state.listening) { recognition.stop(); return; }
      recognition.lang = speechRecognitionMap[languageName()] || 'en-IN';
      try { recognition.start(); state.listening = true; $('dictateButton').classList.add('listening'); $('dictateButton').textContent = '● Listening…'; }
      catch { $('chatError').textContent = 'Voice typing could not start. Check microphone permission, or use Wispr Flow.'; $('chatError').style.display = 'block'; }
    });
  }

  function updateCharacterCount() { $('characterCount').textContent = `${$('messageInput').value.length} / 5000`; }

  async function loadStatus() {
    try {
      const result = await fetch('/api/status', { credentials: 'same-origin' }).then(r => r.json());
      const status = $('connectionStatus');
      status.innerHTML = '<span class="status-dot online"></span> Service online';
      status.querySelector('.status-dot').classList.add('online');
      if (!result.gemini_connected) status.title = 'Backend is online, but GEMINI_API_KEY has not been configured.';
      else status.title = `Gemini key configured · ${result.document_count} document(s) in this chat`;
    } catch { $('connectionStatus').textContent = 'Service unavailable'; }
  }

  $('scanButton').addEventListener('click', scanWebsite);
  $('collegeUrl').addEventListener('keydown', (event) => { if (event.key === 'Enter') scanWebsite(); });
  $('fileInput').addEventListener('change', (event) => uploadFile(event.target.files?.[0]));
  $('chatForm').addEventListener('submit', (event) => { event.preventDefault(); sendQuestion($('messageInput').value); });
  $('messageInput').addEventListener('input', updateCharacterCount);
  $('messageInput').addEventListener('keydown', (event) => {
    if (event.key === 'Enter' && !event.shiftKey) { event.preventDefault(); sendQuestion($('messageInput').value); }
  });
  $('chatMessages').addEventListener('click', (event) => {
    const button = event.target.closest('[data-question]');
    if (button) sendQuestion(button.dataset.question || '');
  });
  $('clearButton').addEventListener('click', async () => {
    if (!window.confirm('Remove all documents added to this chat?')) return;
    try { await api('/api/clear', { method: 'POST', body: '{}' }); renderDocuments([]); setFeedback('scanFeedback', 'Documents cleared.', 'success'); }
    catch (error) { setFeedback('scanFeedback', error.message, 'error'); }
    stopSpeaking();
  });
  const drop = $('uploadDrop');
  ['dragenter', 'dragover'].forEach(type => drop.addEventListener(type, (event) => { event.preventDefault(); drop.classList.add('dragging'); }));
  ['dragleave', 'drop'].forEach(type => drop.addEventListener(type, (event) => { event.preventDefault(); drop.classList.remove('dragging'); }));
  drop.addEventListener('drop', (event) => uploadFile(event.dataTransfer.files?.[0]));
  setupBrowserDictation();
  loadStatus(); refreshDocuments();
})();
