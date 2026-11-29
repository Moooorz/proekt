const CameraPage = {
    stream: null,
    timer: null,
    running: false,
    init() {
        this.video = document.getElementById('cameraVideo');
        this.stage = document.getElementById('cameraStage');
        this.logEl = document.getElementById('recognitionLog');
        this.statusEl = document.getElementById('cameraStatus');
        this.startBtn = document.getElementById('btnStartCamera');
        this.stopBtn = document.getElementById('btnStopCamera');
        this.soundOn = true;
        if (!this.stage) return;
        this.startBtn && this.startBtn.addEventListener('click', () => this.start());
        this.stopBtn && this.stopBtn.addEventListener('click', () => this.stop());
        const soundBtn = document.getElementById('btnSound');
        soundBtn && soundBtn.addEventListener('click', () => {
            this.soundOn = !this.soundOn;
            soundBtn.innerHTML = `<i class="bi bi-volume-${this.soundOn ? 'up' : 'mute'}-fill"></i>`;
            showToast(`Звук ${this.soundOn ? 'включён' : 'выключен'}`);
        });
        const shotBtn = document.getElementById('btnSnapshot');
        shotBtn && shotBtn.addEventListener('click', () => showToast('Кадр сохранён (демо)', 'info'));
        this.start();
    },
    async start() {
        if (this.running) return;
        try {
            if (navigator.mediaDevices && navigator.mediaDevices.getUserMedia) {
                this.stream = await navigator.mediaDevices.getUserMedia({ video: { width: 1280, height: 720 } });
                this.video.srcObject = this.stream;
                this.video.play();
                document.getElementById('cameraPlaceholder').style.display = 'none';
            }
            this.setStatus(true);
        } catch (e) {
            this.setStatus(true, 'Демо-режим (камера недоступна)');
        }
        this.running = true;
        this.startBtn && (this.startBtn.disabled = true);
        this.stopBtn && (this.stopBtn.disabled = false);
        this.scheduleRecognition();
    },
    stop() {
        this.running = false;
        clearTimeout(this.timer);
        if (this.stream) {
            this.stream.getTracks().forEach(t => t.stop());
            this.stream = null;
        }
        this.setStatus(false);
        this.startBtn && (this.startBtn.disabled = false);
        this.stopBtn && (this.stopBtn.disabled = true);
    },
    setStatus(active, text) {
        if (!this.statusEl) return;
        this.statusEl.innerHTML = active
            ? `<span class="live-dot me-2"></span><span class="text-success fw-semibold">${text || 'Система активна'}</span>`
            : `<span class="dot bg-danger me-2"></span><span class="text-danger fw-semibold">Система остановлена</span>`;
    },
    scheduleRecognition() {
        if (!this.running) return;
        this.timer = setTimeout(() => {
            this.recognizeRandom();
            this.scheduleRecognition();
        }, 4500 + Math.random() * 2500);
    },
    recognizeRandom() {
        const person = DEMO_PEOPLE[Math.floor(Math.random() * DEMO_PEOPLE.length)];
        const confidence = (88 + Math.random() * 11).toFixed(1);
        const late = Math.random() < 0.2;
        this.drawFaceBox(late, `${person.first} ${person.last} · ${confidence}%`);
        this.pushLog(person, confidence, late);
        if (this.soundOn) this.beep(late);
        showToast(`${late ? 'Опоздание' : 'Вход'}: ${person.first} ${person.last}`, late ? 'warning' : 'success');
    },
    drawFaceBox(late, label) {
        const old = this.stage.querySelector('.face-box');
        if (old) old.remove();
        const box = document.createElement('div');
        box.className = 'face-box' + (late ? ' late' : '');
        const w = 22 + Math.random() * 14;
        const h = w * 1.3;
        box.style.width = w + '%';
        box.style.height = h + '%';
        box.style.left = (20 + Math.random() * 40) + '%';
        box.style.top = (15 + Math.random() * 35) + '%';
        box.innerHTML = `<span class="face-label">${label}</span>`;
        this.stage.appendChild(box);
    },
    pushLog(person, confidence, late) {
        if (!this.logEl) return;
        const time = new Date().toLocaleTimeString('ru-RU', { hour: '2-digit', minute: '2-digit', second: '2-digit' });
        const item = document.createElement('div');
        item.className = 'list-group-item log-item d-flex align-items-center gap-2 px-3';
        item.innerHTML = `${avatarHtml(person.first + ' ' + person.last, 'avatar-sm')} <div class="flex-grow-1 min-w-0"> <div class="fw-semibold text-truncate">${escapeHtml(person.first + ' ' + person.last)}</div> <div class="small text-muted">${escapeHtml(person.group)} · ${time}</div> </div> <span class="badge bg-${late ? 'warning' : 'success'}">${confidence}%</span>`;
        if (this.logEl.querySelector('.text-center')) this.logEl.innerHTML = '';
        this.logEl.prepend(item);
        while (this.logEl.children.length > 12) this.logEl.lastChild.remove();
    },
    beep(isError) {
        try {
            const ctx = new (window.AudioContext || window.webkitAudioContext)();
            const osc = ctx.createOscillator();
            const gain = ctx.createGain();
            osc.connect(gain); gain.connect(ctx.destination);
            osc.frequency.value = isError ? 320 : 880;
            osc.type = 'sine';
            gain.gain.setValueAtTime(0.08, ctx.currentTime);
            gain.gain.exponentialRampToValueAtTime(0.001, ctx.currentTime + 0.25);
            osc.start(); osc.stop(ctx.currentTime + 0.25);
        } catch (e) { }
    }
};
document.addEventListener('DOMContentLoaded', () => CameraPage.init());