/**
 * Готовый JS-мост для фронтенда Ильи (`frontend/js/api.js`).
 * ==========================================================
 *
 * КАК ПОДКЛЮЧИТЬ (простыми словами):
 * 1. Скопируйте этот файл в папку фронтенда как `frontend/js/api.js`.
 * 2. Подключите его на нужных HTML-страницах перед вашими скриптами:
 *      <script src="js/api.js"></script>
 * 3. Вызывайте готовые методы из `window.FaceAccessAPI`:
 *      - На `login.html`:         await FaceAccessAPI.login(email, password, remember)
 *      - На `index.html`:         const data = await FaceAccessAPI.getDashboard()
 *      - На `camera.html`:        const res = await FaceAccessAPI.recognizeCanvas(canvas, 'cam-1', true)
 *      - На `people.html`:        await FaceAccessAPI.getPeople() / addPersonWithPhoto(formData)
 *      - На `attendance.html`:    await FaceAccessAPI.getAttendance({ date, group, status, search })
 *      - На `analytics.html`:     await FaceAccessAPI.getAnalytics()
 *      - На `reports.html`:       await FaceAccessAPI.generateReport({ date_from, date_to, group })
 *      - На `notifications.html`: await FaceAccessAPI.getNotifications()
 *      - На `settings.html`:      await FaceAccessAPI.getSettings() / saveSettings(patch)
 */

(function (global) {
  "use strict";

  // Если страницы открыты через наш Flask (`python run.py`), API находится на том же домене (`""`).
  // Если Илья временно тестирует через VS Code Live Server (порт 5500), можно задать window.FACEACCESS_API_BASE = "http://127.0.0.1:5000".
  const API_BASE = (global.FACEACCESS_API_BASE || "").replace(/\/$/, "");
  const TOKEN_KEY = "faceaccess_session_token";

  function getToken() {
    return global.sessionStorage.getItem(TOKEN_KEY) || "";
  }

  function setToken(token) {
    if (token) {
      global.sessionStorage.setItem(TOKEN_KEY, token);
    } else {
      global.sessionStorage.removeItem(TOKEN_KEY);
    }
  }

  /**
   * Универсальная обёртка над fetch:
   * - сама подставляет заголовок `Authorization: Bearer <токен>`
   * - сама разбирает JSON и кидает понятную русскую ошибку
   * - если сервер вернул 401 (сессия истекла) — отправляет на `login.html`
   */
  async function apiRequest(path, options) {
    const opts = Object.assign({ method: "GET", headers: {} }, options || {});
    const token = getToken();
    if (token) {
      opts.headers["Authorization"] = "Bearer " + token;
    }
    if (opts.body && !(opts.body instanceof FormData) && !opts.headers["Content-Type"]) {
      opts.headers["Content-Type"] = "application/json";
    }

    const res = await fetch(API_BASE + path, opts);
    if (res.status === 401 && !path.startsWith("/api/auth/")) {
      setToken("");
      if (!global.location.pathname.endsWith("login.html")) {
        global.location.href = "/login.html";
      }
      throw new Error("Сессия истекла, войдите снова.");
    }

    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      throw new Error(data.error || "Ошибка сервера (" + res.status + ")");
    }
    return data;
  }

  const FaceAccessAPI = {
    // --- 1. Вход, первичная настройка и профиль (login.html, profile.html) ---
    getAuthStatus: () => apiRequest("/api/auth/status"),

    setupAdmin: async (firstName, lastName, email, password) => {
      const data = await apiRequest("/api/auth/setup-admin", {
        method: "POST",
        body: JSON.stringify({ first_name: firstName, last_name: lastName, email, password }),
      });
      setToken(data.token);
      return data;
    },

    login: async (email, password, remember) => {
      const data = await apiRequest("/api/auth/login", {
        method: "POST",
        body: JSON.stringify({ email, password, remember: Boolean(remember) }),
      });
      setToken(data.token);
      return data;
    },

    logout: async () => {
      try {
        await apiRequest("/api/auth/logout", { method: "POST" });
      } finally {
        setToken("");
      }
    },

    me: () => apiRequest("/api/auth/me"),
    updateProfile: (patch) => apiRequest("/api/profile", { method: "PUT", body: JSON.stringify(patch) }),
    changePassword: (oldPassword, newPassword) =>
      apiRequest("/api/auth/change-password", {
        method: "POST",
        body: JSON.stringify({ old_password: oldPassword, new_password: newPassword }),
      }),
    getProfileAudit: () => apiRequest("/api/profile/audit"),

    // --- 2. Главная панель (index.html) ---
    getDashboard: () => apiRequest("/api/dashboard"),

    // --- 3. Веб-камера и потоковое распознавание (camera.html) ---
    recognizeCanvas: (canvasElement, cameraId, withExtras) => {
      const imageBase64 = canvasElement.toDataURL("image/jpeg", 0.85);
      return apiRequest("/api/camera/recognize", {
        method: "POST",
        body: JSON.stringify({
          image_base64: imageBase64,
          camera_id: cameraId || "cam-1",
          with_extras: Boolean(withExtras),
        }),
      });
    },
    getCameraLog: () => apiRequest("/api/camera/log"),
    getCameras: () => apiRequest("/api/cameras"),
    getReidMap: () => apiRequest("/api/reid/map"),

    // --- 4. База людей и временные гости (people.html) ---
    getPeople: (params) => {
      const qs = new URLSearchParams(params || {}).toString();
      return apiRequest("/api/people" + (qs ? "?" + qs : ""));
    },
    addPersonWithPhoto: (formData) =>
      apiRequest("/api/people", { method: "POST", body: formData }),
    updatePerson: (id, patch) =>
      apiRequest("/api/people/" + id, { method: "PUT", body: JSON.stringify(patch) }),
    deletePerson: (id) =>
      apiRequest("/api/people/" + id, { method: "DELETE" }),
    addTempGuest: (formData) =>
      apiRequest("/api/guests", { method: "POST", body: formData }),

    // --- 5. Журнал посещений (attendance.html) ---
    getAttendance: (params) => {
      const qs = new URLSearchParams(params || {}).toString();
      return apiRequest("/api/attendance" + (qs ? "?" + qs : ""));
    },
    markCheckout: (id) =>
      apiRequest("/api/attendance/" + id + "/checkout", { method: "POST" }),
    bulkDeleteAttendance: (ids) =>
      apiRequest("/api/attendance/bulk-delete", {
        method: "POST",
        body: JSON.stringify({ ids }),
      }),

    // --- 6. Аналитика и отчёты (analytics.html, reports.html) ---
    getAnalytics: () => apiRequest("/api/analytics"),
    getReports: () => apiRequest("/api/reports"),
    generateReport: (payload) =>
      apiRequest("/api/reports/generate", { method: "POST", body: JSON.stringify(payload) }),

    // --- 7. Уведомления (notifications.html) ---
    getNotifications: (params) => {
      const qs = new URLSearchParams(params || {}).toString();
      return apiRequest("/api/notifications" + (qs ? "?" + qs : ""));
    },
    markAllNotificationsRead: () =>
      apiRequest("/api/notifications/read-all", { method: "POST" }),
    clearNotifications: () =>
      apiRequest("/api/notifications", { method: "DELETE" }),
    saveNotificationTemplates: (templates) =>
      apiRequest("/api/notifications/templates", { method: "PUT", body: JSON.stringify(templates) }),

    // --- 8. Настройки, пользователи, аудит (settings.html) ---
    getSettings: () => apiRequest("/api/settings"),
    saveSettings: (patch) =>
      apiRequest("/api/settings", { method: "PUT", body: JSON.stringify(patch) }),
    getUsers: () => apiRequest("/api/users"),
    createUser: (payload) =>
      apiRequest("/api/users", { method: "POST", body: JSON.stringify(payload) }),
    deleteUser: (id) =>
      apiRequest("/api/users/" + id, { method: "DELETE" }),
    getAudit: () => apiRequest("/api/audit"),
    getSystemAbout: () => apiRequest("/api/system/about"),
  };

  global.FaceAccessAPI = FaceAccessAPI;
})(window);
