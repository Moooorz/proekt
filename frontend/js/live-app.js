/**
 * Главный контроллер живого фронтенда (`frontend/js/live-app.js`).
 * ================================================================
 *
 * Зачем нужен этот файл (простыми словами):
 * Полностью заменяет ВСЕ заглушки Ильи (`DEMO_ATTENDANCE`, `DEMO_PEOPLE`,
 * `DEMO_NOTIFICATIONS`, фейковые числа 156/142, демо-камеру и демо-графики)
 * на НАСТОЯЩИЕ данные из Flask-бэкенда и нейросети `face_recognizer`.
 *
 * Автоматически смотрит на `<body data-page="...">` и запускает нужный модуль:
 * - dashboard      (index.html)
 * - camera         (camera.html)
 * - attendance     (attendance.html)
 * - people         (people.html)
 * - analytics      (analytics.html)
 * - reports        (reports.html)
 * - notifications  (notifications.html)
 * - settings       (settings.html)
 * - profile        (profile.html)
 */

(function () {
  "use strict";

  const API = window.FaceAccessAPI;
  const esc = API.escapeHtml;
  const toast = API.notify;

  function initialsOf(fullName) {
    const parts = String(fullName || "?")
      .trim()
      .split(/\s+/)
      .filter(Boolean);
    if (parts.length === 0) return "?";
    return parts
      .slice(0, 2)
      .map((p) => p[0].toUpperCase())
      .join("");
  }

  function avatarColor(name) {
    const palette = ["#0d6efd", "#198754", "#6f42c1", "#d63384", "#fd7e14", "#20c997", "#0dcaf0"];
    let hash = 0;
    for (let i = 0; i < String(name).length; i++) {
      hash = (hash * 31 + String(name).charCodeAt(i)) >>> 0;
    }
    return palette[hash % palette.length];
  }

  function statusBadge(status) {
    const map = {
      "Присутствует": "bg-success",
      "Опоздал": "bg-warning text-dark",
      "Вышел": "bg-secondary",
      "Отсутствует": "bg-danger",
    };
    const cls = map[status] || "bg-info";
    return '<span class="badge ' + cls + '">' + esc(status) + "</span>";
  }

  function todayIso() {
    return new Date().toISOString().slice(0, 10);
  }

  function daysAgoIso(days) {
    const d = new Date();
    d.setDate(d.getDate() - days);
    return d.toISOString().slice(0, 10);
  }

  function setText(id, value) {
    const el = document.getElementById(id);
    if (el) el.textContent = String(value);
  }

  // Если на внутренней странице нет токена — отправляем на login.html
  function ensureAuthenticated() {
    const page = document.body.dataset.page;
    if (!page || page === "login") return true;
    if (!API.getToken()) {
      window.location.href = "login.html";
      return false;
    }
    return true;
  }

  // =========================================================================
  // 0. ЕДИНЫЙ ПЕРЕКЛЮЧАТЕЛЬ ТЕМЫ (СВЕТЛАЯ / ТЁМНАЯ) + СИНХРОНИЗАЦИЯ С C++ APP
  // =========================================================================
  function initThemeControls() {
    function normalizeTheme(val) {
      return val === "dark" ? "dark" : "light";
    }

    function updateThemeButtons(mode) {
      const btn = document.getElementById("faLiveThemeToggle");
      if (!btn) return;
      if (mode === "dark") {
        btn.innerHTML = '<i class="bi bi-sun-fill text-warning me-1"></i><span>Светлая тема</span>';
        btn.setAttribute("aria-label", "Переключить на светлую тему");
      } else {
        btn.innerHTML = '<i class="bi bi-moon-stars-fill me-1"></i><span>Тёмная тема</span>';
        btn.setAttribute("aria-label", "Переключить на тёмную тему");
      }
    }

    function applyTheme(mode, syncBackend) {
      const normalized = normalizeTheme(mode);
      document.documentElement.setAttribute("data-bs-theme", normalized);
      document.documentElement.setAttribute("data-theme", normalized);
      try {
        localStorage.setItem("fa-theme", normalized);
        localStorage.setItem("theme", normalized);
      } catch (_) {}
      updateThemeButtons(normalized);
      if (syncBackend && API && API.getToken && API.getToken()) {
        API.saveSettings({ ui: { theme: normalized } }).catch(() => {});
      }
    }

    // Приоритет: параметр ?theme=dark|light от C++ приложения -> localStorage -> light
    const urlTheme = new URLSearchParams(window.location.search).get("theme");
    const saved = urlTheme || localStorage.getItem("fa-theme") || localStorage.getItem("theme") || "light";
    applyTheme(saved, false);

    window.toggleTheme = function () {
      const cur = document.documentElement.getAttribute("data-bs-theme") === "dark" ? "dark" : "light";
      applyTheme(cur === "dark" ? "light" : "dark", true);
    };

    // Вставляем заметную кнопку переключения темы в шапку (#topbar) или как компактную кнопку сверху справа
    function mountToggleButton() {
      if (document.getElementById("faLiveThemeToggle")) {
        updateThemeButtons(document.documentElement.getAttribute("data-bs-theme"));
        return;
      }
      const btn = document.createElement("button");
      btn.type = "button";
      btn.id = "faLiveThemeToggle";
      btn.className = "btn btn-outline-secondary btn-sm d-inline-flex align-items-center text-nowrap";
      btn.addEventListener("click", window.toggleTheme);

      const topbar = document.getElementById("topbar");
      if (topbar) {
        const rightGroup = topbar.querySelector(".topbar-actions, .d-flex:last-child");
        if (rightGroup) {
          rightGroup.prepend(btn);
        } else {
          btn.classList.add("ms-auto");
          topbar.appendChild(btn);
        }
      } else {
        btn.className += " position-fixed top-0 end-0 m-3 shadow-sm";
        btn.style.zIndex = "1050";
        document.body.appendChild(btn);
      }
      updateThemeButtons(document.documentElement.getAttribute("data-bs-theme"));
    }

    // Даём main.js Ильи дорисовать #topbar, затем монтируем кнопку
    mountToggleButton();
    setTimeout(mountToggleButton, 120);
  }

  // =========================================================================
  // 1. ДАШБОРД (`index.html`)
  // =========================================================================
  async function initDashboardPage() {
    let weekChart = null;
    let pieChart = null;
    let monthChart = null;
    let cachedDash = null;

    function renderWeekChart(series) {
      const ctx = document.getElementById("attendanceChart");
      if (!ctx || typeof Chart === "undefined") return;
      if (weekChart) weekChart.destroy();
      weekChart = new Chart(ctx, {
        type: "bar",
        data: {
          labels: series.map((d) => d.label + " (" + d.date.slice(5) + ")"),
          datasets: [
            { label: "Вовремя", data: series.map((d) => d.present), backgroundColor: "#198754", borderRadius: 4 },
            { label: "Опоздания", data: series.map((d) => d.late), backgroundColor: "#ffc107", borderRadius: 4 },
          ],
        },
        options: {
          responsive: true,
          maintainAspectRatio: false,
          scales: { y: { beginAtZero: true, ticks: { precision: 0 } } },
        },
      });
    }

    function renderPieChart(pie) {
      const ctx = document.getElementById("statusPieChart");
      if (!ctx || typeof Chart === "undefined") return;
      if (pieChart) pieChart.destroy();
      pieChart = new Chart(ctx, {
        type: "doughnut",
        data: {
          labels: ["Присутствуют", "Опоздали", "Не пришли"],
          datasets: [
            {
              data: [pie.present || 0, pie.late || 0, pie.absent || 0],
              backgroundColor: ["#198754", "#ffc107", "#dc3545"],
            },
          ],
        },
        options: { responsive: true, maintainAspectRatio: false },
      });
    }

    function renderMonthChart(series) {
      const ctx = document.getElementById("monthTrendChart");
      if (!ctx || typeof Chart === "undefined") return;
      if (monthChart) monthChart.destroy();
      monthChart = new Chart(ctx, {
        type: "line",
        data: {
          labels: series.map((d) => d.label),
          datasets: [
            {
              label: "Всего проходов",
              data: series.map((d) => d.total),
              borderColor: "#0d6efd",
              backgroundColor: "rgba(13,110,253,0.12)",
              fill: true,
              tension: 0.3,
            },
            {
              label: "Опозданий",
              data: series.map((d) => d.late),
              borderColor: "#ffc107",
              tension: 0.3,
            },
          ],
        },
        options: {
          responsive: true,
          maintainAspectRatio: false,
          scales: { y: { beginAtZero: true, ticks: { precision: 0 } } },
        },
      });
    }

    async function loadDashboard() {
      const data = await API.getDashboard();
      cachedDash = data;
      const k = data.kpi || {};

      setText("kpiTotalPeople", k.total_people ?? 0);
      setText("kpiCameToday", k.came_today ?? 0);
      setText("kpiCameSub", "из " + (k.total_people ?? 0) + " активных (" + (k.attendance_pct ?? 0) + "%)");
      setText("kpiLateToday", k.late_today ?? 0);
      setText("kpiAbsentToday", k.absent_today ?? 0);
      setText("kpiAvgTime", k.avg_check_in || "—");
      setText("kpiInBuilding", k.in_building ?? 0);
      setText("kpiUpdatedText", "обновлено в " + new Date().toLocaleTimeString("ru-RU").slice(0, 5));

      renderWeekChart(data.weekly_series || []);
      renderPieChart(data.status_pie || {});
      renderMonthChart(data.monthly_series || []);

      // Топ-5 «жаворонков»
      const birdsEl = document.getElementById("earlyBirdsList");
      if (birdsEl) {
        const birds = data.early_birds || [];
        if (birds.length === 0) {
          birdsEl.innerHTML =
            '<div class="list-group-item text-center text-muted py-4 small">Сегодня ещё никто не отмечен. Откройте «Камера» и пройдите распознавание.</div>';
        } else {
          birdsEl.innerHTML = birds
            .map(
              (b, idx) =>
                '<div class="list-group-item d-flex align-items-center gap-2">' +
                '<span class="badge ' + (idx === 0 ? "bg-warning text-dark" : "bg-secondary") + '">' + (idx + 1) + "</span>" +
                '<span class="avatar avatar-sm" style="background:' + avatarColor(b.name) + '">' + esc(initialsOf(b.name)) + "</span>" +
                '<div class="flex-grow-1"><div class="fw-semibold">' + esc(b.name) + '</div><small class="text-muted">' + esc(b.group || "—") + "</small></div>" +
                '<div class="text-end"><div class="fw-semibold">' + esc(b.check_in) + "</div>" + statusBadge(b.status) + "</div>" +
                "</div>"
            )
            .join("");
        }
      }

      // Тепловая карта пиковых часов
      const heatEl = document.getElementById("heatmap");
      if (heatEl) {
        const peaks = data.peak_hours || [];
        const maxCnt = Math.max(1, ...peaks.map((p) => p.count));
        heatEl.innerHTML =
          '<div class="row g-2">' +
          peaks
            .map((p) => {
              const alpha = (0.12 + (p.count / maxCnt) * 0.78).toFixed(2);
              const textCls = p.count / maxCnt > 0.5 ? "text-white" : "text-dark";
              return (
                '<div class="col"><div class="p-3 rounded text-center ' + textCls + '" style="background:rgba(13,110,253,' + alpha + ')">' +
                '<div class="small fw-semibold">' + esc(p.hour) + "</div>" +
                '<div class="h5 mb-0">' + p.count + "</div></div></div>"
              );
            })
            .join("") +
          "</div>";
      }

      // Таблица посещений сегодня
      const tbody = document.getElementById("attendanceTableBody");
      if (tbody) {
        const rows = data.today_attendance || [];
        if (rows.length === 0) {
          tbody.innerHTML =
            '<tr><td colspan="7" class="text-center text-muted py-4">За сегодня посещений пока нет. Добавьте людей на странице «Люди» и включите «Камеру».</td></tr>';
        } else {
          tbody.innerHTML = rows
            .map(
              (r) =>
                "<tr>" +
                '<td><span class="avatar avatar-sm" style="background:' + avatarColor(r.name) + '">' + esc(initialsOf(r.name)) + "</span></td>" +
                '<td class="fw-semibold">' + esc(r.name) + "</td>" +
                '<td class="text-muted">' + esc(r.group || "—") + "</td>" +
                "<td>" + esc(r.check_in) + "</td>" +
                "<td>" + esc(r.check_out || "—") + "</td>" +
                "<td>" + statusBadge(r.status) + "</td>" +
                '<td>' +
                (r.check_out === "—" || !r.check_out
                  ? '<button class="btn btn-sm btn-outline-secondary btn-checkout" data-id="' + r.id + '"><i class="bi bi-box-arrow-right me-1"></i>Выход</button>'
                  : '<span class="text-muted small">Завершено</span>') +
                "</td></tr>"
            )
            .join("");

          tbody.querySelectorAll(".btn-checkout").forEach((btn) => {
            btn.addEventListener("click", async () => {
              await API.markCheckout(Number(btn.dataset.id));
              toast("Выход отмечен", "success");
              loadDashboard();
            });
          });
        }
      }
    }

    const btnCurr = document.getElementById("btnCurrentWeek");
    const btnPrev = document.getElementById("btnPrevWeek");
    if (btnCurr && btnPrev) {
      btnCurr.addEventListener("click", () => {
        btnCurr.classList.add("active");
        btnPrev.classList.remove("active");
        if (cachedDash) renderWeekChart(cachedDash.weekly_series || []);
      });
      btnPrev.addEventListener("click", () => {
        btnPrev.classList.add("active");
        btnCurr.classList.remove("active");
        if (cachedDash) renderWeekChart(cachedDash.prev_weekly_series || []);
      });
    }

    const btnPrint = document.getElementById("btnPrintDash");
    if (btnPrint) btnPrint.addEventListener("click", () => window.print());

    const btnExcel = document.getElementById("btnDashExcel");
    if (btnExcel) {
      btnExcel.addEventListener("click", () =>
        API.downloadFile("/api/attendance/export?format=excel&date=" + todayIso(), "attendance_today_excel.csv")
      );
    }
    const btnPdf = document.getElementById("btnDashPdf");
    if (btnPdf) {
      btnPdf.addEventListener("click", () =>
        API.openPrintableReport("/api/attendance/export?format=pdf&date=" + todayIso())
      );
    }

    await loadDashboard();
  }

  // =========================================================================
  // 2. ЖИВАЯ КАМЕРА И РАСПОЗНАВАНИЕ (`camera.html`)
  // =========================================================================
  async function initCameraPage() {
    const video = document.getElementById("cameraVideo");
    const overlay = document.getElementById("cameraOverlay");
    const placeholder = document.getElementById("cameraPlaceholder");
    const btnStart = document.getElementById("btnStartCamera");
    const btnStop = document.getElementById("btnStopCamera");
    const btnSnap = document.getElementById("btnSnapshot");
    const btnSound = document.getElementById("btnSound");
    const camIdSelect = document.getElementById("cameraIdSelect");
    const resSelect = document.getElementById("cameraResolutionSelect");
    const logEl = document.getElementById("recognitionLog");
    const statusEl = document.getElementById("cameraStatus");

    let stream = null;
    let loopTimer = null;
    let inFlight = false;
    let soundOn = true;
    const captureCanvas = document.createElement("canvas");

    function playBeep(ok) {
      if (!soundOn) return;
      try {
        const ctx = new (window.AudioContext || window.webkitAudioContext)();
        const osc = ctx.createOscillator();
        const gain = ctx.createGain();
        osc.type = "sine";
        osc.frequency.value = ok ? 880 : 320;
        gain.gain.value = 0.06;
        osc.connect(gain);
        gain.connect(ctx.destination);
        osc.start();
        osc.stop(ctx.currentTime + 0.12);
      } catch (_) {}
    }

    function drawBoxOnOverlay(card) {
      if (!overlay || !video || !video.videoWidth) return;
      overlay.width = video.videoWidth;
      overlay.height = video.videoHeight;
      const ctx = overlay.getContext("2d");
      ctx.clearRect(0, 0, overlay.width, overlay.height);
      const box = card && card.box;
      if (!box) return;

      const matched = Boolean(card.matched);
      ctx.strokeStyle = matched ? "#198754" : "#dc3545";
      ctx.lineWidth = 3;
      ctx.strokeRect(box.x, box.y, box.w, box.h);

      const label = matched
        ? (card.name || "Узнан") + " (" + Math.round((card.confidence || 0) * 100) + "%)"
        : "Неизвестное лицо";
      ctx.font = "bold 16px system-ui, sans-serif";
      const tw = ctx.measureText(label).width + 14;
      ctx.fillStyle = matched ? "rgba(25,135,84,0.9)" : "rgba(220,53,69,0.9)";
      ctx.fillRect(box.x, Math.max(0, box.y - 28), tw, 26);
      ctx.fillStyle = "#ffffff";
      ctx.fillText(label, box.x + 7, Math.max(18, box.y - 9));
    }

    function renderCameraLog(events) {
      if (!logEl) return;
      if (!events || events.length === 0) {
        logEl.innerHTML =
          '<div class="list-group-item text-muted text-center py-4"><i class="bi bi-camera-video display-6"></i><p class="mt-2 mb-0">Нажмите «Запустить» — здесь появятся реальные события с нейросети.</p></div>';
        return;
      }
      logEl.innerHTML = events
        .map((ev) => {
          const matched = Boolean(ev.matched);
          const conf = Math.round((ev.confidence || 0) * 100);
          const emo = ev.emotion && ev.emotion.dominant_emotion ? " · эмоция: " + ev.emotion.dominant_emotion : "";
          const badge = matched
            ? '<span class="badge bg-success">' + conf + "%</span>"
            : '<span class="badge bg-danger">' + esc(ev.status || "unknown") + "</span>";
          return (
            '<div class="list-group-item">' +
            '<div class="d-flex justify-content-between align-items-center">' +
            '<span class="fw-semibold">' + esc(matched ? ev.name : "Неизвестное лицо") + "</span>" +
            badge +
            "</div>" +
            '<div class="small text-muted mt-1">Камера: ' + esc(ev.camera_id || "cam-1") + esc(emo) +
            (ev.latency_ms ? " · " + Math.round(ev.latency_ms) + " мс" : "") + "</div>" +
            "</div>"
          );
        })
        .join("");
    }

    async function loadCameraStatsAndLog() {
      try {
        const [settingsData, aboutData, logData] = await Promise.all([
          API.getSettings(),
          API.getSystemAbout(),
          API.getCameraLog(),
        ]);
        const thr = settingsData.settings && settingsData.settings.recognition && settingsData.settings.recognition.threshold_pct;
        setText("camThreshold", (thr || 85) + "%");
        setText("camAccuracy", aboutData.avg_confidence_pct ? aboutData.avg_confidence_pct + "%" : "—");
        renderCameraLog(logData.events || []);
      } catch (err) {
        toast(err.message, "danger");
      }
    }

    async function sendCurrentFrame(manual) {
      if (!stream || !video || !video.videoWidth || inFlight) return;
      inFlight = true;
      try {
        captureCanvas.width = video.videoWidth;
        captureCanvas.height = video.videoHeight;
        captureCanvas.getContext("2d").drawImage(video, 0, 0);
        const camId = camIdSelect ? camIdSelect.value : "cam-1";
        const card = await API.recognizeCanvas(captureCanvas, camId, true);

        const hasFace = card.status !== "no_face" && card.status !== "rate_limited";
        setText("faceCount", hasFace ? 1 : 0);
        drawBoxOnOverlay(hasFace ? card : null);

        if (card.matched) {
          setText("lastEvent", card.name + " (" + Math.round((card.confidence || 0) * 100) + "%)");
          playBeep(true);
          if (manual) toast("Распознан: " + card.name, "success");
        } else if (card.status === "unknown") {
          setText("lastEvent", "Неизвестное лицо");
          playBeep(false);
          if (manual) toast("Лицо не найдено в базе", "warning");
        } else if (manual) {
          setText("lastEvent", "Лицо не обнаружено");
          toast("Лицо в кадре не обнаружено", "info");
        }

        const logData = await API.getCameraLog();
        renderCameraLog(logData.events || []);
        API.sendHeartbeat(camId).catch(() => {});
      } catch (err) {
        if (manual) toast(err.message, "danger");
      } finally {
        inFlight = false;
      }
    }

    async function startCamera() {
      const [w, h] = String(resSelect ? resSelect.value : "1280x720")
        .replace("×", "x")
        .split("x")
        .map(Number);
      try {
        stream = await navigator.mediaDevices.getUserMedia({
          video: { width: { ideal: w || 1280 }, height: { ideal: h || 720 }, facingMode: "user" },
          audio: false,
        });
        video.srcObject = stream;
        await video.play();
        if (placeholder) placeholder.classList.add("d-none");
        if (btnStart) btnStart.disabled = true;
        if (btnStop) btnStop.disabled = false;
        if (statusEl) {
          statusEl.innerHTML = '<span class="live-dot me-2"></span><span class="text-success fw-semibold">Поток активен (ML live)</span>';
        }
        loopTimer = setInterval(() => sendCurrentFrame(false), 1400);
        toast("Веб-камера запущена — поток отправляется в ML-модуль", "success");
      } catch (err) {
        toast("Нет доступа к веб-камере: " + err.message, "danger");
      }
    }

    function stopCamera() {
      if (loopTimer) {
        clearInterval(loopTimer);
        loopTimer = null;
      }
      if (stream) {
        stream.getTracks().forEach((t) => t.stop());
        stream = null;
      }
      if (video) video.srcObject = null;
      if (overlay) overlay.getContext("2d").clearRect(0, 0, overlay.width, overlay.height);
      if (placeholder) placeholder.classList.remove("d-none");
      if (btnStart) btnStart.disabled = false;
      if (btnStop) btnStop.disabled = true;
      if (statusEl) {
        statusEl.innerHTML = '<span class="text-muted fw-semibold">Камера остановлена</span>';
      }
      setText("faceCount", 0);
    }

    if (btnStart) btnStart.addEventListener("click", startCamera);
    if (btnStop) btnStop.addEventListener("click", stopCamera);
    if (btnSnap) btnSnap.addEventListener("click", () => sendCurrentFrame(true));
    if (btnSound) {
      btnSound.addEventListener("click", () => {
        soundOn = !soundOn;
        btnSound.innerHTML = soundOn
          ? '<i class="bi bi-volume-up-fill me-1"></i>Звук: Вкл'
          : '<i class="bi bi-volume-mute-fill me-1"></i>Звук: Выкл';
      });
    }
    window.addEventListener("beforeunload", stopCamera);
    await loadCameraStatsAndLog();
  }

  // =========================================================================
  // 3. ЖУРНАЛ ПОСЕЩЕНИЙ (`attendance.html`)
  // =========================================================================
  async function initAttendancePage() {
    const dateInput = document.getElementById("attDate");
    const searchInput = document.getElementById("attSearch");
    const groupSelect = document.getElementById("attGroup");
    const statusSelect = document.getElementById("attStatus");
    const tbody = document.getElementById("attendanceTableBody");
    const checkAll = document.getElementById("attCheckAll");

    if (dateInput && !dateInput.value) dateInput.value = "";

    function currentParams() {
      const p = {};
      if (dateInput && dateInput.value) p.date = dateInput.value;
      if (searchInput && searchInput.value.trim()) p.search = searchInput.value.trim();
      if (groupSelect && groupSelect.value && groupSelect.value !== "Все") p.group = groupSelect.value;
      if (statusSelect && statusSelect.value && statusSelect.value !== "Все") p.status = statusSelect.value;
      return p;
    }

    async function loadAttendance() {
      const data = await API.getAttendance(currentParams());
      const rows = data.items || [];
      setText("attCount", "Найдено: " + rows.length);
      if (!tbody) return;
      if (rows.length === 0) {
        tbody.innerHTML = '<tr><td colspan="8" class="text-center text-muted py-4">Записей посещений по заданным фильтрам нет.</td></tr>';
        return;
      }
      tbody.innerHTML = rows
        .map(
          (r) =>
            "<tr>" +
            '<td><input type="checkbox" class="form-check-input att-row-cb" value="' + r.id + '"></td>' +
            '<td><span class="avatar avatar-sm" style="background:' + avatarColor(r.name) + '">' + esc(initialsOf(r.name)) + "</span></td>" +
            '<td class="fw-semibold">' + esc(r.name) + '<div class="small text-muted">' + esc(r.date) + "</div></td>" +
            '<td class="text-muted">' + esc(r.group || "—") + "</td>" +
            "<td>" + esc(r.check_in) + "</td>" +
            "<td>" + esc(r.check_out || "—") + "</td>" +
            "<td>" + statusBadge(r.status) + "</td>" +
            '<td class="text-nowrap">' +
            (r.check_out === "—" || !r.check_out
              ? '<button class="btn btn-sm btn-outline-secondary btn-att-out" data-id="' + r.id + '" title="Отметить выход"><i class="bi bi-box-arrow-right"></i></button>'
              : "") +
            "</td></tr>"
        )
        .join("");

      tbody.querySelectorAll(".btn-att-out").forEach((btn) => {
        btn.addEventListener("click", async () => {
          await API.markCheckout(Number(btn.dataset.id));
          toast("Выход отмечен", "success");
          loadAttendance();
        });
      });
    }

    const btnSearch = document.getElementById("btnAttSearch");
    if (btnSearch) btnSearch.addEventListener("click", loadAttendance);
    [dateInput, groupSelect, statusSelect].forEach((el) => el && el.addEventListener("change", loadAttendance));
    if (searchInput) {
      searchInput.addEventListener("keydown", (e) => {
        if (e.key === "Enter") loadAttendance();
      });
    }

    if (checkAll) {
      checkAll.addEventListener("change", () => {
        document.querySelectorAll(".att-row-cb").forEach((cb) => {
          cb.checked = checkAll.checked;
        });
      });
    }

    const btnBulkDel = document.getElementById("btnAttBulkDelete");
    if (btnBulkDel) {
      btnBulkDel.addEventListener("click", async () => {
        const ids = Array.from(document.querySelectorAll(".att-row-cb:checked")).map((cb) => Number(cb.value));
        if (ids.length === 0) return toast("Выберите хотя бы одну запись", "warning");
        await API.bulkDeleteAttendance(ids);
        toast("Удалено записей: " + ids.length, "success");
        loadAttendance();
      });
    }

    const bindExport = (id, fmt, filename) => {
      const el = document.getElementById(id);
      if (!el) return;
      el.addEventListener("click", () => {
        const qs = new URLSearchParams(Object.assign({ format: fmt }, currentParams())).toString();
        if (fmt === "pdf") {
          API.openPrintableReport("/api/attendance/export?" + qs);
        } else {
          API.downloadFile("/api/attendance/export?" + qs, filename);
        }
      });
    };
    bindExport("btnAttCsv", "csv", "attendance.csv");
    bindExport("btnAttExcel", "excel", "attendance_excel.csv");
    bindExport("btnAttPdf", "pdf", "attendance.html");

    await loadAttendance();
  }

  // =========================================================================
  // 4. БАЗА ЛЮДЕЙ + ЗАГРУЗКА ФОТО В ML (`people.html`)
  // =========================================================================
  async function initPeoplePage() {
    const groupFilter = document.getElementById("peopleFilterGroup");
    const statusFilter = document.getElementById("peopleFilterStatus");
    const searchFilter = document.getElementById("peopleFilterSearch");
    const tbody = document.getElementById("peopleTableBody");
    const dropZone = document.getElementById("personDropZone");
    const photoInput = document.getElementById("personPhotoInput");
    const photoPreview = document.getElementById("personPhotoPreview");

    let selectedPhotoFile = null;
    let enrollStream = null;
    const btnStartEnrollCam = document.getElementById("btnEnrollStartCam");
    const btnSnapEnrollCam = document.getElementById("btnEnrollSnapCam");
    const btnStopEnrollCam = document.getElementById("btnEnrollStopCam");
    const enrollCamBox = document.getElementById("enrollCamBox");
    const enrollCamVideo = document.getElementById("enrollCamVideo");

    function stopEnrollCamera() {
      if (enrollStream) {
        enrollStream.getTracks().forEach((t) => t.stop());
        enrollStream = null;
      }
      if (enrollCamVideo) enrollCamVideo.srcObject = null;
      if (enrollCamBox) enrollCamBox.classList.add("d-none");
    }

    if (dropZone && photoInput) {
      dropZone.addEventListener("click", () => photoInput.click());
      photoInput.addEventListener("change", () => {
        selectedPhotoFile = photoInput.files[0] || null;
        if (selectedPhotoFile && photoPreview) {
          photoPreview.textContent = "Выбрано фото: " + selectedPhotoFile.name;
          photoPreview.classList.remove("d-none");
        }
      });
    }

    if (btnStartEnrollCam && enrollCamVideo && enrollCamBox) {
      btnStartEnrollCam.addEventListener("click", async () => {
        try {
          stopEnrollCamera();
          enrollStream = await navigator.mediaDevices.getUserMedia({
            video: { width: { ideal: 640 }, height: { ideal: 480 }, facingMode: "user" },
            audio: false,
          });
          enrollCamVideo.srcObject = enrollStream;
          await enrollCamVideo.play();
          enrollCamBox.classList.remove("d-none");
        } catch (err) {
          toast("Не удалось открыть веб-камеру: " + err.message, "danger");
        }
      });
    }

    if (btnSnapEnrollCam && enrollCamVideo) {
      btnSnapEnrollCam.addEventListener("click", () => {
        if (!enrollStream || !enrollCamVideo.videoWidth) {
          return toast("Камера ещё не готова", "warning");
        }
        const canvas = document.createElement("canvas");
        canvas.width = enrollCamVideo.videoWidth;
        canvas.height = enrollCamVideo.videoHeight;
        canvas.getContext("2d").drawImage(enrollCamVideo, 0, 0);
        canvas.toBlob(
          (blob) => {
            if (!blob) return toast("Не удалось сделать снимок", "danger");
            selectedPhotoFile = new File([blob], "camera_face_" + Date.now() + ".jpg", {
              type: "image/jpeg",
            });
            if (photoPreview) {
              photoPreview.textContent = "Снимок с камеры готов (" + Math.round(blob.size / 1024) + " КБ)";
              photoPreview.classList.remove("d-none");
            }
            stopEnrollCamera();
            toast("Фото лица снято с камеры — нажмите «Добавить и обучить»", "success");
          },
          "image/jpeg",
          0.92
        );
      });
    }

    if (btnStopEnrollCam) {
      btnStopEnrollCam.addEventListener("click", stopEnrollCamera);
    }

    const addModalEl = document.getElementById("addPersonModal");
    if (addModalEl) {
      addModalEl.addEventListener("hidden.bs.modal", stopEnrollCamera);
    }

    async function loadPeople() {
      const params = {};
      if (groupFilter && groupFilter.value && groupFilter.value !== "Все группы") params.group = groupFilter.value;
      if (statusFilter) {
        if (statusFilter.value === "Активные") params.active = "true";
        if (statusFilter.value === "Деактивированные") params.active = "false";
      }
      if (searchFilter && searchFilter.value.trim()) params.search = searchFilter.value.trim();

      const data = await API.getPeople(params);
      const list = data.items || [];
      setText("peopleTotalBadge", list.length);

      if (!tbody) return;
      if (list.length === 0) {
        tbody.innerHTML =
          '<tr><td colspan="10" class="text-center text-muted py-4">База людей пока пуста. Нажмите «Добавить человека» и загрузите фото лица!</td></tr>';
        return;
      }

      tbody.innerHTML = list
        .map(
          (p) =>
            "<tr>" +
            '<td><span class="avatar avatar-sm" style="background:' + avatarColor(p.full_name) + '">' + esc(initialsOf(p.full_name)) + "</span></td>" +
            '<td class="fw-semibold">' + esc(p.first_name) + "</td>" +
            "<td>" + esc(p.last_name) + "</td>" +
            '<td class="text-muted">' + esc(p.group_name || "—") + "</td>" +
            "<td>" + (p.email ? '<a href="mailto:' + esc(p.email) + '" class="text-decoration-none">' + esc(p.email) + "</a>" : "—") + "</td>" +
            "<td>" + esc(p.phone || "—") + "</td>" +
            '<td><span class="badge ' + (p.reference_count > 0 ? "bg-info text-dark" : "bg-light text-muted border") + '">' + p.reference_count + " фото</span></td>" +
            '<td><span class="badge bg-' + (p.active ? "success" : "secondary") + '">' + (p.active ? "Активен" : "Деактивирован") + "</span></td>" +
            '<td class="text-muted small">' + esc(p.added || "") + "</td>" +
            '<td class="text-nowrap">' +
            '<button class="btn btn-sm btn-outline-secondary me-1 btn-toggle-person" data-id="' + p.id + '" data-active="' + (p.active ? "1" : "0") + '" title="Вкл/выкл доступ"><i class="bi bi-power"></i></button>' +
            '<button class="btn btn-sm btn-outline-danger btn-del-person" data-id="' + p.id + '" title="Удалить из SQL и ML"><i class="bi bi-trash"></i></button>' +
            "</td></tr>"
        )
        .join("");

      tbody.querySelectorAll(".btn-toggle-person").forEach((btn) => {
        btn.addEventListener("click", async () => {
          const nextActive = btn.dataset.active !== "1";
          await API.updatePerson(Number(btn.dataset.id), { active: nextActive });
          toast(nextActive ? "Человек активирован" : "Доступ приостановлен", "info");
          loadPeople();
        });
      });

      tbody.querySelectorAll(".btn-del-person").forEach((btn) => {
        btn.addEventListener("click", async () => {
          await API.deletePerson(Number(btn.dataset.id));
          toast("Удалён из базы и ML-векторов", "success");
          loadPeople();
        });
      });
    }

    const btnSavePerson = document.getElementById("btnSavePerson");
    if (btnSavePerson) {
      btnSavePerson.addEventListener("click", async () => {
        const first = (document.getElementById("personFirstName")?.value || "").trim();
        const last = (document.getElementById("personLastName")?.value || "").trim();
        if (!first) return toast("Введите имя", "warning");

        const fd = new FormData();
        fd.append("first_name", first);
        fd.append("last_name", last);
        fd.append("group_name", (document.getElementById("personGroup")?.value || "10 класс").trim());
        fd.append("email", (document.getElementById("personEmail")?.value || "").trim());
        fd.append("phone", (document.getElementById("personPhone")?.value || "").trim());
        fd.append("notes", (document.getElementById("personNotes")?.value || "").trim());
        fd.append("active", document.getElementById("personActive")?.checked ? "true" : "false");
        if (selectedPhotoFile) fd.append("photo", selectedPhotoFile);

        btnSavePerson.disabled = true;
        try {
          const res = await API.addPersonWithPhoto(fd);
          if (res.doppelganger_warning) {
            toast("Добавлен! Внимание: похож на " + res.doppelganger_warning, "warning");
          } else {
            toast(selectedPhotoFile ? "Человек добавлен и обучен в ML!" : "Карточка создана (без фото)", "success");
          }
          document.getElementById("addPersonForm")?.reset();
          selectedPhotoFile = null;
          if (photoPreview) photoPreview.classList.add("d-none");
          const modalEl = document.getElementById("addPersonModal");
          if (modalEl && window.bootstrap) window.bootstrap.Modal.getOrCreateInstance(modalEl).hide();
          await loadPeople();
        } catch (err) {
          toast(err.message, "danger");
        } finally {
          btnSavePerson.disabled = false;
        }
      });
    }

    const btnExport = document.getElementById("btnPeopleExport");
    if (btnExport) {
      btnExport.addEventListener("click", () => API.downloadFile("/api/people/export", "people_export.csv"));
    }
    const btnMysql = document.getElementById("btnPeopleExportMysql");
    if (btnMysql) {
      btnMysql.addEventListener("click", () => API.downloadFile("/api/people/export-mysql", "embeddings_mysql.json"));
    }

    [groupFilter, statusFilter].forEach((el) => el && el.addEventListener("change", loadPeople));
    if (searchFilter) searchFilter.addEventListener("input", loadPeople);

    await loadPeople();
  }

  // =========================================================================
  // 5. АНАЛИТИКА (`analytics.html`)
  // =========================================================================
  async function initAnalyticsPage() {
    const data = await API.getAnalytics();
    const fc = data.forecast_tomorrow || {};
    const cl = data.clusters || {};

    setText("anForecastExpected", fc.expected_count ?? 0);
    setText("anForecastPct", (fc.expected_pct ?? 0) + "%");
    setText("anForecastDays", fc.basis_days ?? 0);
    setText(
      "anForecastSummary",
      fc.basis_days > 0
        ? "На основе " + fc.basis_days + " дней реальной статистики ожидается явка ~" + fc.expected_count + " чел. (" + fc.expected_pct + "%)."
        : "Пока недостаточно данных — отметьте первые проходы через камеру, чтобы построить прогноз."
    );

    setText("clLarksCount", (cl.larks ? cl.larks.count : 0) + " чел.");
    setText("clOwlsCount", (cl.owls ? cl.owls.count : 0) + " чел.");
    setText("clUnstableCount", (cl.unstable ? cl.unstable.count : 0) + " чел.");

    const anomEl = document.getElementById("anomaliesList");
    if (anomEl) {
      const list = data.anomalies || [];
      if (list.length === 0) {
        anomEl.innerHTML = '<div class="list-group-item text-muted text-center py-3 small">Аномалий не обнаружено — все приходят стабильно.</div>';
      } else {
        anomEl.innerHTML = list
          .map(
            (a) =>
              '<div class="list-group-item d-flex justify-content-between align-items-start">' +
              '<div><div class="fw-semibold">' + esc(a.person) + " — " + esc(a.title) + '</div><small class="text-muted">' + esc(a.details) + "</small></div>" +
              '<span class="badge bg-warning text-dark">Проверить</span></div>'
          )
          .join("");
      }
    }

    if (typeof Chart !== "undefined") {
      const gComp = data.group_comparison || [];
      const cmpCtx = document.getElementById("compareChart");
      if (cmpCtx) {
        new Chart(cmpCtx, {
          type: "bar",
          data: {
            labels: gComp.length ? gComp.map((g) => g.group) : ["Нет данных"],
            datasets: [{ label: "Проходов", data: gComp.length ? gComp.map((g) => g.visits) : [0], backgroundColor: "#0d6efd", borderRadius: 4 }],
          },
          options: { responsive: true, maintainAspectRatio: false, scales: { y: { beginAtZero: true, ticks: { precision: 0 } } } },
        });
      }

      const clCtx = document.getElementById("clusterChart");
      if (clCtx) {
        new Chart(clCtx, {
          type: "doughnut",
          data: {
            labels: ["Жаворонки", "Совы", "Нестабильные"],
            datasets: [
              {
                data: [
                  cl.larks ? cl.larks.count : 0,
                  cl.owls ? cl.owls.count : 0,
                  cl.unstable ? cl.unstable.count : 0,
                ],
                backgroundColor: ["#198754", "#ffc107", "#dc3545"],
              },
            ],
          },
          options: { responsive: true, maintainAspectRatio: false },
        });
      }

      const dyn = data.monthly_dynamics || [];
      const dynCtx = document.getElementById("dynamicsChart");
      if (dynCtx) {
        new Chart(dynCtx, {
          type: "line",
          data: {
            labels: dyn.length ? dyn.map((d) => d.month) : ["Нет данных"],
            datasets: [
              { label: "Всего проходов", data: dyn.length ? dyn.map((d) => d.total_visits) : [0], borderColor: "#0d6efd", tension: 0.3 },
              { label: "Опозданий", data: dyn.length ? dyn.map((d) => d.late_visits) : [0], borderColor: "#ffc107", tension: 0.3 },
            ],
          },
          options: { responsive: true, maintainAspectRatio: false, scales: { y: { beginAtZero: true, ticks: { precision: 0 } } } },
        });
      }
    }
  }

  // =========================================================================
  // 6. ОТЧЁТЫ (`reports.html`)
  // =========================================================================
  async function initReportsPage() {
    const tplEl = document.getElementById("reportTemplate");
    const fromEl = document.getElementById("reportDateFrom");
    const toEl = document.getElementById("reportDateTo");
    const typeEl = document.getElementById("reportType");
    const groupEl = document.getElementById("reportGroup");
    const statusEl = document.getElementById("reportStatus");
    const histEl = document.getElementById("reportsHistoryList");
    const previewBody = document.getElementById("reportPreviewBody");

    let activeReportId = null;

    if (fromEl) fromEl.value = daysAgoIso(7);
    if (toEl) toEl.value = todayIso();

    if (tplEl) {
      tplEl.addEventListener("change", () => {
        if (tplEl.value === "week") fromEl.value = daysAgoIso(7);
        if (tplEl.value === "month") fromEl.value = daysAgoIso(30);
        if (tplEl.value === "semester") fromEl.value = daysAgoIso(120);
        toEl.value = todayIso();
      });
    }

    function renderPreview(rep) {
      activeReportId = rep ? rep.id : null;
      setText("repTotal", rep ? rep.total_records : 0);
      setText("repPct", (rep ? rep.attendance_pct : 0) + "%");
      setText("repLate", rep ? rep.late_count : 0);
      if (!previewBody) return;
      const rows = (rep && rep.rows) || [];
      if (rows.length === 0) {
        previewBody.innerHTML = '<tr><td colspan="4" class="text-center text-muted py-3">В этом отчёте нет записей за выбранный период.</td></tr>';
        return;
      }
      previewBody.innerHTML = rows
        .slice(0, 50)
        .map(
          (r) =>
            "<tr><td>" + esc(r.name) + "</td><td>" + esc(r.group || "—") + "</td><td>" + esc(r.date + " " + r.check_in) + "</td><td>" + statusBadge(r.status) + "</td></tr>"
        )
        .join("");
    }

    async function loadReports() {
      const data = await API.getReports();
      const items = data.items || [];
      if (histEl) {
        if (items.length === 0) {
          histEl.innerHTML = '<div class="list-group-item text-muted text-center py-3 small">Отчёты ещё не формировались. Выберите параметры выше и нажмите «Сгенерировать отчёт».</div>';
        } else {
          histEl.innerHTML = items
            .map(
              (r) =>
                '<div class="list-group-item d-flex justify-content-between align-items-center flex-wrap gap-2">' +
                '<div><div class="fw-semibold">' + esc(r.title) + '</div><small class="text-muted">' + esc(r.date_from) + " — " + esc(r.date_to) + " · записей: " + r.total_records + "</small></div>" +
                '<div class="d-flex gap-2">' +
                '<button class="btn btn-sm btn-outline-primary btn-rep-view" data-id="' + r.id + '">Открыть</button>' +
                '<button class="btn btn-sm btn-outline-danger btn-rep-pdf" data-id="' + r.id + '"><i class="bi bi-file-earmark-pdf"></i> PDF</button>' +
                '<button class="btn btn-sm btn-outline-success btn-rep-xls" data-id="' + r.id + '"><i class="bi bi-file-earmark-excel"></i> Excel</button>' +
                "</div></div>"
            )
            .join("");

          histEl.querySelectorAll(".btn-rep-view").forEach((b) =>
            b.addEventListener("click", () => renderPreview(items.find((x) => x.id === Number(b.dataset.id))))
          );
          histEl.querySelectorAll(".btn-rep-pdf").forEach((b) =>
            b.addEventListener("click", () => API.openPrintableReport("/api/reports/" + b.dataset.id + "/download?format=pdf"))
          );
          histEl.querySelectorAll(".btn-rep-xls").forEach((b) =>
            b.addEventListener("click", () => API.downloadFile("/api/reports/" + b.dataset.id + "/download?format=excel", "report_" + b.dataset.id + ".csv"))
          );
        }
      }
      if (items.length > 0 && !activeReportId) renderPreview(items[0]);
    }

    const btnGen = document.getElementById("btnGenerateReport");
    if (btnGen) {
      btnGen.addEventListener("click", async () => {
        const res = await API.generateReport({
          date_from: fromEl.value,
          date_to: toEl.value,
          report_type: typeEl.value,
          group: groupEl.value,
          status: statusEl.value === "Все" ? null : statusEl.value,
        });
        toast("Отчёт сформирован", "success");
        renderPreview(res.report);
        await loadReports();
      });
    }

    const btnPrevPdf = document.getElementById("btnPreviewPdf");
    if (btnPrevPdf) {
      btnPrevPdf.addEventListener("click", () => {
        if (!activeReportId) return toast("Сначала сформируйте отчёт", "warning");
        API.openPrintableReport("/api/reports/" + activeReportId + "/download?format=pdf");
      });
    }
    const btnPrevXls = document.getElementById("btnPreviewExcel");
    if (btnPrevXls) {
      btnPrevXls.addEventListener("click", () => {
        if (!activeReportId) return toast("Сначала сформируйте отчёт", "warning");
        API.downloadFile("/api/reports/" + activeReportId + "/download?format=excel", "report_" + activeReportId + ".csv");
      });
    }

    await loadReports();
  }

  // =========================================================================
  // 7. УВЕДОМЛЕНИЯ (`notifications.html`)
  // =========================================================================
  async function initNotificationsPage() {
    const typeEl = document.getElementById("filterType");
    const searchEl = document.getElementById("filterSearch");
    const listEl = document.getElementById("notificationsList");

    async function loadNotifs() {
      const data = await API.getNotifications({
        type: typeEl ? typeEl.value : "all",
        search: searchEl ? searchEl.value.trim() : "",
      });
      const list = data.items || [];
      setText("notifCount", (data.unread || 0) + " новых");
      if (!listEl) return;
      if (list.length === 0) {
        listEl.innerHTML = '<div class="list-group-item text-muted text-center py-4 small">Уведомлений пока нет.</div>';
        return;
      }
      listEl.innerHTML = list
        .map(
          (n) =>
            '<div class="list-group-item ' + (n.read ? "opacity-75" : "") + '">' +
            '<div class="d-flex gap-3"><i class="bi ' + esc(n.icon) + " text-" + esc(n.type) + ' fs-4"></i>' +
            '<div class="flex-grow-1"><div class="d-flex justify-content-between"><div class="fw-semibold">' + esc(n.title) + '</div><small class="text-muted">' + esc(n.time) + "</small></div>" +
            '<div class="small text-muted mt-1">' + esc(n.message) + "</div>" +
            (!n.read ? '<span class="badge bg-primary mt-2">Новое</span>' : "") +
            "</div></div></div>"
        )
        .join("");
    }

    async function loadTemplates() {
      const data = await API.getNotificationTemplates();
      const t = data.templates || {};
      const setVal = (id, v) => {
        const el = document.getElementById(id);
        if (el && v != null) el.value = v;
      };
      setVal("tplLate", t.late);
      setVal("tplAbsent", t.absent);
      setVal("tplSystem", t.system);
      setVal("tplUnknown", t.unknown);
    }

    document.getElementById("markAllRead")?.addEventListener("click", async () => {
      await API.markAllNotificationsRead();
      toast("Все уведомления прочитаны", "success");
      loadNotifs();
    });
    document.getElementById("clearAll")?.addEventListener("click", async () => {
      await API.clearNotifications();
      toast("Лента уведомлений очищена", "info");
      loadNotifs();
    });
    document.getElementById("btnSaveTemplates")?.addEventListener("click", async () => {
      await API.saveNotificationTemplates({
        late: document.getElementById("tplLate")?.value || "",
        absent: document.getElementById("tplAbsent")?.value || "",
        system: document.getElementById("tplSystem")?.value || "",
        unknown: document.getElementById("tplUnknown")?.value || "",
      });
      toast("Шаблоны уведомлений сохранены", "success");
    });

    typeEl?.addEventListener("change", loadNotifs);
    searchEl?.addEventListener("input", loadNotifs);
    await Promise.all([loadNotifs(), loadTemplates()]);
  }

  // =========================================================================
  // 8. НАСТРОЙКИ (`settings.html`)
  // =========================================================================
  async function initSettingsPage() {
    async function loadAll() {
      const [sRes, aboutRes] = await Promise.all([API.getSettings(), API.getSystemAbout()]);
      const s = sRes.settings || {};

      // Камера
      if (s.camera) {
        const elDev = document.getElementById("setCamDevice");
        const elRes = document.getElementById("setCamRes");
        const elFps = document.getElementById("setCamFps");
        const elMax = document.getElementById("setCamMaxFaces");
        if (elDev) elDev.value = s.camera.device || "Камера #1 (USB 2.0)";
        if (elRes) elRes.value = s.camera.resolution || "1280x720";
        if (elFps) elFps.value = s.camera.scan_fps || 10;
        if (elMax) elMax.value = s.camera.max_faces || 10;
      }

      // Распознавание
      if (s.recognition) {
        const elThr = document.getElementById("setRecThreshold");
        if (elThr) {
          elThr.value = s.recognition.threshold_pct || 85;
          setText("setRecThresholdVal", elThr.value + "%");
        }
        const setChk = (id, v) => {
          const e = document.getElementById(id);
          if (e) e.checked = Boolean(v);
        };
        setChk("livenessCheck", s.recognition.liveness_check);
        setChk("antiSpoof", s.recognition.anti_spoof);
        setChk("emotionDetect", s.recognition.emotion_detect);
      }

      // Уведомления
      if (s.notifications) {
        const setChk = (id, v) => {
          const e = document.getElementById(id);
          if (e) e.checked = Boolean(v);
        };
        setChk("notifTelegram", s.notifications.telegram);
        setChk("notifEmail", s.notifications.email);
        setChk("notifPush", s.notifications.browser_push);
        setChk("notifOnLate", s.notifications.on_late);
        setChk("notifOnAbsent", s.notifications.on_absent);
        setChk("notifOnError", s.notifications.on_error);
      }

      // О системе (реальные данные!)
      setText("aboutVersion", aboutRes.version || "3.0.0");
      setText("aboutDb", String(aboutRes.db_backend || "sqlite").toUpperCase() + (aboutRes.aes_encryption ? " + AES-256-GCM" : ""));
      setText("aboutAttendanceCount", (aboutRes.total_attendance ?? 0) + " проходов");
      setText("aboutPeopleCount", aboutRes.people_count ?? 0);
      setText("aboutAvgAccuracy", aboutRes.avg_confidence_pct ? aboutRes.avg_confidence_pct + "%" : "—");
      setText(
        "backupLastInfo",
        s.backup && s.backup.last_backup_at ? "Последний бэкап: " + s.backup.last_backup_at.replace("T", " ").slice(0, 19) : "Бэкап ещё не создавался"
      );

      // Пользователи и логи (только для админа)
      try {
        const [uRes, auditRes] = await Promise.all([API.getUsers(), API.getAudit()]);
        const uBody = document.getElementById("settingsUsersBody");
        if (uBody) {
          uBody.innerHTML = (uRes.items || [])
            .map(
              (u) =>
                "<tr><td>" + esc(u.full_name) + "</td><td>" + esc(u.email) + '</td><td><span class="badge bg-primary">' + esc(u.role) + "</span></td>" +
                '<td><button class="btn btn-sm btn-outline-danger btn-del-user" data-id="' + u.id + '"><i class="bi bi-trash"></i></button></td></tr>'
            )
            .join("");
          uBody.querySelectorAll(".btn-del-user").forEach((b) =>
            b.addEventListener("click", async () => {
              try {
                await API.deleteUser(Number(b.dataset.id));
                toast("Администратор удалён", "info");
                loadAll();
              } catch (e) {
                toast(e.message, "danger");
              }
            })
          );
        }

        const logsPre = document.getElementById("systemLogsPre");
        if (logsPre) {
          const adminLines = (auditRes.admin_audit || []).map(
            (a) => "[" + a.created_at.replace("T", " ").slice(0, 19) + "] ADMIN " + a.user_email + " — " + a.action
          );
          const mlLines = ((auditRes.ml_audit && auditRes.ml_audit.entries) || []).map(
            (e) => "[" + (e.timestamp || "") + "] ML    " + (e.event_type || "event") + " — " + JSON.stringify(e.details || {})
          );
          const combined = adminLines.concat(mlLines);
          logsPre.textContent = combined.length ? combined.join("\n") : "Логи пока пусты.";
        }
      } catch (_) {}
    }

    document.getElementById("setRecThreshold")?.addEventListener("input", (e) => {
      setText("setRecThresholdVal", e.target.value + "%");
    });

    document.getElementById("btnSaveSettings")?.addEventListener("click", async () => {
      await API.saveSettings({
        camera: {
          device: document.getElementById("setCamDevice")?.value || "Камера #1 (USB 2.0)",
          resolution: document.getElementById("setCamRes")?.value || "1280x720",
          scan_fps: Number(document.getElementById("setCamFps")?.value || 10),
          max_faces: Number(document.getElementById("setCamMaxFaces")?.value || 10),
        },
        recognition: {
          threshold_pct: Number(document.getElementById("setRecThreshold")?.value || 85),
          liveness_check: Boolean(document.getElementById("livenessCheck")?.checked),
          anti_spoof: Boolean(document.getElementById("antiSpoof")?.checked),
          emotion_detect: Boolean(document.getElementById("emotionDetect")?.checked),
        },
        notifications: {
          telegram: Boolean(document.getElementById("notifTelegram")?.checked),
          email: Boolean(document.getElementById("notifEmail")?.checked),
          browser_push: Boolean(document.getElementById("notifPush")?.checked),
          on_late: Boolean(document.getElementById("notifOnLate")?.checked),
          on_absent: Boolean(document.getElementById("notifOnAbsent")?.checked),
          on_error: Boolean(document.getElementById("notifOnError")?.checked),
        },
        backup: {
          auto_backup: Boolean(document.getElementById("autoBackup")?.checked),
        },
      });
      toast("Настройки сохранены в базе данных!", "success");
    });

    document.getElementById("btnBackupDownload")?.addEventListener("click", () => {
      API.downloadFile("/api/backup/export", "faceaccess_backup.json");
    });

    const restoreInput = document.getElementById("backupRestoreInput");
    document.getElementById("btnBackupRestore")?.addEventListener("click", () => restoreInput?.click());
    restoreInput?.addEventListener("change", async () => {
      const file = restoreInput.files[0];
      if (!file) return;
      try {
        const json = JSON.parse(await file.text());
        const res = await API.restoreBackup(json);
        toast("Бэкап восстановлен (людей: " + res.restored_people + ")", "success");
        loadAll();
      } catch (e) {
        toast("Ошибка файла бэкапа: " + e.message, "danger");
      }
    });

    document.getElementById("btnCreateAdminUser")?.addEventListener("click", async () => {
      const email = (document.getElementById("newUserEmail")?.value || "").trim();
      const password = document.getElementById("newUserPassword")?.value || "";
      const first = (document.getElementById("newUserFirst")?.value || "Оператор").trim();
      const role = document.getElementById("newUserRole")?.value || "operator";
      try {
        await API.createUser({ first_name: first, last_name: "", email, password, role });
        toast("Пользователь создан", "success");
        document.getElementById("addUserForm")?.reset();
        const m = document.getElementById("addUserModal");
        if (m && window.bootstrap) window.bootstrap.Modal.getOrCreateInstance(m).hide();
        loadAll();
      } catch (e) {
        toast(e.message, "danger");
      }
    });

    await loadAll();
  }

  // =========================================================================
  // 9. ПРОФИЛЬ АДМИНИСТРАТОРА (`profile.html`)
  // =========================================================================
  async function initProfilePage() {
    async function loadProfile() {
      const [meRes, auditRes] = await Promise.all([API.me(), API.getProfileAudit()]);
      const u = meRes.user || {};
      setText("profAvatar", initialsOf(u.full_name));
      setText("profFullName", u.full_name || "Администратор");
      setText("profRole", u.role === "admin" ? "Администратор системы" : "Оператор");

      const setVal = (id, v) => {
        const e = document.getElementById(id);
        if (e) e.value = v || "";
      };
      setVal("profFirstName", u.first_name);
      setVal("profLastName", u.last_name);
      setVal("profEmail", u.email);
      setVal("profPhone", u.phone);

      const auditEl = document.getElementById("profileAuditList");
      if (auditEl) {
        const items = auditRes.items || [];
        auditEl.innerHTML = items.length
          ? items
              .map(
                (a) =>
                  '<div class="list-group-item d-flex justify-content-between align-items-center">' +
                  '<div><i class="bi ' + esc(a.icon) + " text-" + esc(a.color) + ' me-2"></i>' + esc(a.action) + "</div>" +
                  '<small class="text-muted">' + esc(a.created_at.replace("T", " ").slice(0, 16)) + "</small></div>"
              )
              .join("")
          : '<div class="list-group-item text-muted text-center py-3 small">История действий пока пуста.</div>';
      }
    }

    document.getElementById("btnSaveProfile")?.addEventListener("click", async () => {
      await API.updateProfile({
        first_name: document.getElementById("profFirstName")?.value || "",
        last_name: document.getElementById("profLastName")?.value || "",
        email: document.getElementById("profEmail")?.value || "",
        phone: document.getElementById("profPhone")?.value || "",
      });
      toast("Профиль обновлён", "success");
      loadProfile();
    });

    document.getElementById("btnChangePassword")?.addEventListener("click", async () => {
      const oldPw = document.getElementById("profOldPass")?.value || "";
      const newPw = document.getElementById("profNewPass")?.value || "";
      const repPw = document.getElementById("profRepeatPass")?.value || "";
      if (newPw !== repPw) return toast("Новые пароли не совпадают", "warning");
      try {
        await API.changePassword(oldPw, newPw);
        toast("Пароль успешно изменён", "success");
        document.getElementById("profOldPass").value = "";
        document.getElementById("profNewPass").value = "";
        document.getElementById("profRepeatPass").value = "";
      } catch (e) {
        toast(e.message, "danger");
      }
    });

    document.getElementById("btnLogout")?.addEventListener("click", async (e) => {
      e.preventDefault();
      await API.logout();
      window.location.href = "login.html";
    });

    await loadProfile();
  }

  // =========================================================================
  // ЗАПУСК НУЖНОГО КОНТРОЛЛЕРА ПО `data-page`
  // =========================================================================
  document.addEventListener("DOMContentLoaded", () => {
    initThemeControls();
    if (!ensureAuthenticated()) return;
    const page = document.body.dataset.page;
    const handlers = {
      dashboard: initDashboardPage,
      camera: initCameraPage,
      attendance: initAttendancePage,
      people: initPeoplePage,
      analytics: initAnalyticsPage,
      reports: initReportsPage,
      notifications: initNotificationsPage,
      settings: initSettingsPage,
      profile: initProfilePage,
    };
    const fn = handlers[page];
    if (fn) {
      fn().catch((err) => toast(err.message || "Ошибка загрузки данных", "danger"));
    }
  });
})();
