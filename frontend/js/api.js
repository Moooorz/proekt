/**
 * Единый API-клиент для фронтенда (`frontend/js/api.js`).
 * =======================================================
 *
 * Как работает (простыми словами):
 * Все 10 HTML-страниц обращаются к Flask-серверу через `window.FaceAccessAPI`.
 * - Автоматически добавляет заголовок `Authorization: Bearer <токен>`.
 * - Синхронизирует `localStorage['fa-auth']` и `localStorage['fa-user']`,
 *   чтобы сайдбар и шапка из `js/main.js` Ильи работали без конфликтов.
 * - Умеет безопасно скачивать файлы (CSV/Excel/JSON-бэкап) и открывать
 *   печатные отчёты (PDF) с авторизацией.
 */

(function (global) {
  "use strict";

  const API_BASE = (global.FACEACCESS_API_BASE || "").replace(/\/$/, "");
  const TOKEN_KEY = "faceaccess_session_token";

  function getToken() {
    return global.sessionStorage.getItem(TOKEN_KEY) || global.localStorage.getItem(TOKEN_KEY) || "";
  }

  function setToken(token, remember, userEmail) {
    if (token) {
      global.sessionStorage.setItem(TOKEN_KEY, token);
      if (remember) {
        global.localStorage.setItem(TOKEN_KEY, token);
      } else {
        global.localStorage.removeItem(TOKEN_KEY);
      }
      // Совместимость с js/main.js Ильи
      global.localStorage.setItem("fa-auth", "true");
      if (userEmail) global.localStorage.setItem("fa-user", userEmail);
    } else {
      global.sessionStorage.removeItem(TOKEN_KEY);
      global.localStorage.removeItem(TOKEN_KEY);
      global.localStorage.removeItem("fa-auth");
      global.localStorage.removeItem("fa-user");
    }
  }

  function escapeHtml(value) {
    return String(value == null ? "" : value)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function notify(message, type) {
    if (typeof global.showToast === "function") {
      global.showToast(message, type || "info");
    } else {
      console.log("[" + (type || "info") + "]", message);
    }
  }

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
        global.location.href = "login.html";
      }
      throw new Error("Требуется вход в систему");
    }

    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      throw new Error(data.error || "Ошибка сервера (" + res.status + ")");
    }
    return data;
  }

  async function downloadFile(path, fallbackFilename) {
    const token = getToken();
    const res = await fetch(API_BASE + path, {
      headers: token ? { Authorization: "Bearer " + token } : {},
    });
    if (res.status === 401) {
      setToken("");
      global.location.href = "login.html";
      return;
    }
    if (!res.ok) {
      throw new Error("Не удалось скачать файл (" + res.status + ")");
    }
    const blob = await res.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = fallbackFilename || "export.csv";
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
  }

  async function openPrintableReport(path) {
    const token = getToken();
    const res = await fetch(API_BASE + path, {
      headers: token ? { Authorization: "Bearer " + token } : {},
    });
    if (!res.ok) throw new Error("Не удалось сформировать печатный отчёт");
    const htmlText = await res.text();
    const blob = new Blob([htmlText], { type: "text/html;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = "faceaccess_report.html";
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
  }

  const FaceAccessAPI = {
    getToken,
    setToken,
    escapeHtml,
    notify,
    downloadFile,
    openPrintableReport,

    // --- 1. Авторизация и профиль ---
    getHealth: () => apiRequest("/api/health"),
    getAuthStatus: () => apiRequest("/api/auth/status"),

    setupAdmin: async (firstName, lastName, email, password) => {
      const data = await apiRequest("/api/auth/setup-admin", {
        method: "POST",
        body: JSON.stringify({ first_name: firstName, last_name: lastName, email, password }),
      });
      setToken(data.token, true, data.user && data.user.email);
      return data;
    },

    login: async (email, password, remember) => {
      const data = await apiRequest("/api/auth/login", {
        method: "POST",
        body: JSON.stringify({ email, password, remember: Boolean(remember) }),
      });
      setToken(data.token, Boolean(remember), data.user && data.user.email);
      return data;
    },

    logout: async () => {
      try {
        await apiRequest("/api/auth/logout", { method: "POST" });
      } catch (_) {
        // Игнорируем, если токен уже истёк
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

    // --- 2. Дашборд ---
    getDashboard: () => apiRequest("/api/dashboard"),

    // --- 3. Камера и мульти-камера ---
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
    clearCameraLog: () => apiRequest("/api/camera/log", { method: "DELETE" }),
    getCameras: () => apiRequest("/api/cameras"),
    sendHeartbeat: (cameraId) =>
      apiRequest("/api/cameras/heartbeat", {
        method: "POST",
        body: JSON.stringify({ camera_id: cameraId || "cam-1" }),
      }),
    getReidMap: () => apiRequest("/api/reid/map"),

    // --- 4. База людей и временные гости ---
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

    // --- 5. Журнал посещений ---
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

    // --- 6. Аналитика и отчёты ---
    getAnalytics: () => apiRequest("/api/analytics"),
    getReports: () => apiRequest("/api/reports"),
    generateReport: (payload) =>
      apiRequest("/api/reports/generate", { method: "POST", body: JSON.stringify(payload) }),

    // --- 7. Уведомления ---
    getNotifications: (params) => {
      const qs = new URLSearchParams(params || {}).toString();
      return apiRequest("/api/notifications" + (qs ? "?" + qs : ""));
    },
    markAllNotificationsRead: () =>
      apiRequest("/api/notifications/read-all", { method: "POST" }),
    clearNotifications: () =>
      apiRequest("/api/notifications", { method: "DELETE" }),
    getNotificationTemplates: () => apiRequest("/api/notifications/templates"),
    saveNotificationTemplates: (templates) =>
      apiRequest("/api/notifications/templates", { method: "PUT", body: JSON.stringify(templates) }),

    // --- 8. Настройки, бэкапы, пользователи, аудит, 152-ФЗ ---
    getSettings: () => apiRequest("/api/settings"),
    saveSettings: (patch) =>
      apiRequest("/api/settings", { method: "PUT", body: JSON.stringify(patch) }),
    restoreBackup: (jsonObj) =>
      apiRequest("/api/backup/restore", { method: "POST", body: JSON.stringify(jsonObj) }),
    getUsers: () => apiRequest("/api/users"),
    createUser: (payload) =>
      apiRequest("/api/users", { method: "POST", body: JSON.stringify(payload) }),
    deleteUser: (id) =>
      apiRequest("/api/users/" + id, { method: "DELETE" }),
    getAudit: () => apiRequest("/api/audit"),
    getSystemAbout: () => apiRequest("/api/system/about"),
    emergencyPurge: (adminToken) =>
      apiRequest("/api/emergency/purge", {
        method: "POST",
        headers: { "X-Admin-Token": adminToken },
      }),
  };

  global.FaceAccessAPI = FaceAccessAPI;
})(window);
