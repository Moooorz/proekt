const NAV_ITEMS = [
    { page: 'dashboard',     href: 'index.html',         icon: 'bi-grid-1x2-fill',            label: 'Дашборд' },
    { page: 'camera',        href: 'camera.html',        icon: 'bi-camera-video-fill',        label: 'Распознавание' },
    { page: 'attendance',    href: 'attendance.html',    icon: 'bi-calendar2-check-fill',     label: 'Посещения' },
    { page: 'people',        href: 'people.html',        icon: 'bi-people-fill',              label: 'Люди' },
    { page: 'reports',       href: 'reports.html',       icon: 'bi-file-earmark-bar-graph-fill', label: 'Отчёты' },
    { page: 'analytics',     href: 'analytics.html',     icon: 'bi-graph-up-arrow',           label: 'Аналитика' }
];

const NAV_ITEMS_2 = [
    { page: 'notifications', href: 'notifications.html', icon: 'bi-bell-fill',   label: 'Уведомления' },
    { page: 'settings',      href: 'settings.html',      icon: 'bi-gear-fill',   label: 'Настройки' },
    { page: 'profile',       href: 'profile.html',       icon: 'bi-person-fill', label: 'Профиль' }
];

const PAGE_TITLES = {
    dashboard: 'Главный дашборд', camera: 'Распознавание лиц', attendance: 'Посещения',
    people: 'Управление людьми', reports: 'Отчёты', analytics: 'Аналитика',
    notifications: 'Уведомления', settings: 'Настройки', profile: 'Профиль администратора'
};

function renderSidebar() {
    const el = document.getElementById('sidebar');
    if (!el) return;
    const current = document.body.dataset.page;
    const link = (it) => `<li class="nav-item"> <a class="nav-link ${it.page === current ? 'active' : ''}" href="${it.href}"> <i class="bi ${it.icon}"></i><span>${it.label}</span> </a> </li>`;
    el.innerHTML = `<a class="sidebar-brand" href="index.html"> <span class="logo-badge"><i class="bi bi-shield-lock-fill"></i></span> <span>FaceAccess</span> </a> <nav class="sidebar-nav"> <ul class="nav flex-column gap-1"> ${NAV_ITEMS.map(link).join('')} </ul> <div class="sidebar-section">Система</div> <ul class="nav flex-column gap-1"> ${NAV_ITEMS_2.map(link).join('')} </ul> </nav> <div class="mt-auto p-3 small text-muted border-top"> <div class="d-flex align-items-center gap-2"> <span class="live-dot"></span> Система активна </div> <div class="mt-1">v3.0 · Flask + DeepFace</div> </div>`;
}

function renderTopbar() {
    const el = document.getElementById('topbar');
    if (!el) return;
    const title = PAGE_TITLES[document.body.dataset.page] || '';
    el.innerHTML = `<button class="btn btn-icon d-lg-none" id="sidebarToggle" aria-label="Меню"><i class="bi bi-list"></i></button> <h1 class="h5 mb-0 me-auto d-none d-md-block">${title}</h1> <div class="d-none d-md-block text-end small lh-sm me-2"> <div id="currentDate" class="text-muted"></div> <div id="currentTime" class="fw-semibold"></div> </div> <button class="btn btn-icon" onclick="toggleTheme()" title="Сменить тему" aria-label="Сменить тему"> <i class="bi ${isDark() ? 'bi-sun-fill' : 'bi-moon-stars-fill'}"></i> </button> <div class="dropdown"> <button class="btn btn-icon position-relative" data-bs-toggle="dropdown" aria-label="Уведомления"> <i class="bi bi-bell-fill"></i> <span class="badge rounded-pill bg-danger notif-badge">3</span> </button> <div class="dropdown-menu dropdown-menu-end shadow p-0" style="width:340px"> <div class="px-3 py-2 border-bottom d-flex justify-content-between align-items-center"> <strong>Уведомления</strong> <button class="btn btn-sm btn-link p-0 text-decoration-none" onclick="showToast('Все отмечены прочитанными')">Прочитать все</button> </div> <div class="list-group list-group-flush"> <a href="notifications.html" class="list-group-item list-group-item-action"> <div class="d-flex gap-2"><i class="bi bi-exclamation-triangle-fill text-warning"></i> <div><div class="small fw-semibold">Опоздание: Козлов Д.</div> <div class="small text-muted">Вошёл в 09:05 · 12 минут назад</div></div></div> </a> <a href="notifications.html" class="list-group-item list-group-item-action"> <div class="d-flex gap-2"><i class="bi bi-person-x-fill text-danger"></i> <div><div class="small fw-semibold">Не пришла: Волкова Е.</div> <div class="small text-muted">Отсутствует сегодня · 1 час назад</div></div></div> </a> <a href="notifications.html" class="list-group-item list-group-item-action"> <div class="d-flex gap-2"><i class="bi bi-check-circle-fill text-success"></i> <div><div class="small fw-semibold">Система запущена</div> <div class="small text-muted">Камера #1 подключена · 08:00</div></div></div> </a> </div> <a href="notifications.html" class="dropdown-item text-center py-2 border-top small">Все уведомления</a> </div> </div> <div class="dropdown"> <button class="btn btn-icon p-1" data-bs-toggle="dropdown" aria-label="Профиль"> ${avatarHtml('Илья Админов')} </button> <ul class="dropdown-menu dropdown-menu-end shadow"> <li class="px-3 py-2"><div class="fw-semibold">Илья Админов</div><div class="small text-muted">admin@faceaccess.ru</div></li> <li><hr class="dropdown-divider"></li> <li><a class="dropdown-item" href="profile.html"><i class="bi bi-person me-2"></i>Профиль</a></li> <li><a class="dropdown-item" href="settings.html"><i class="bi bi-gear me-2"></i>Настройки</a></li> <li><hr class="dropdown-divider"></li> <li><a class="dropdown-item text-danger" href="login.html" onclick="localStorage.removeItem('fa-auth')"> <i class="bi bi-box-arrow-right me-2"></i>Выйти</a></li> </ul> </div>`;
}

function startClock() {
    const dEl = document.getElementById('currentDate');
    const tEl = document.getElementById('currentTime');
    if (!dEl || !tEl) return;
    const tick = () => {
        const now = new Date();
        dEl.textContent = now.toLocaleDateString('ru-RU', { weekday: 'short', day: '2-digit', month: 'long', year: 'numeric' });
        tEl.textContent = now.toLocaleTimeString('ru-RU', { hour: '2-digit', minute: '2-digit', second: '2-digit' });
    };
    tick();
    setInterval(tick, 1000);
}

function initSidebarToggle() {
    const btn = document.getElementById('sidebarToggle');
    const sidebar = document.getElementById('sidebar');
    const backdrop = document.getElementById('sidebarBackdrop');
    if (!btn || !sidebar) return;
    btn.addEventListener('click', () => {
        sidebar.classList.toggle('show');
        backdrop && backdrop.classList.toggle('show');
    });
    backdrop && backdrop.addEventListener('click', () => {
        sidebar.classList.remove('show');
        backdrop.classList.remove('show');
    });
}

function renderHeatmap(containerId) {
    const el = document.getElementById(containerId);
    if (!el) return;
    const days = ['Пн', 'Вт', 'Ср', 'Чт', 'Пт', 'Сб', 'Вс'];
    const hours = Array.from({ length: 12 }, (_, i) => i + 8);
    let html = '<div class="hm-label"></div>' + hours.map(h => `<div class="hm-label">${h}</div>`).join('');
    days.forEach((d, di) => {
        html += `<div class="hm-label">${d}</div>`;
        hours.forEach((h, hi) => {
            const base = (h === 8 || h === 9) ? 0.85 : (h >= 12 && h <= 14 ? 0.45 : 0.15);
            const v = Math.max(0.04, base * (0.6 + Math.random() * 0.6) * (di > 4 ? 0.25 : 1));
            html += `<div class="hm-cell" title="${d}, ${h}:00 — ${Math.round(v * 100)}% нагрузки" style="background: rgba(13,110,253,${v.toFixed(2)})"></div>`;
        });
    });
    el.innerHTML = html;
}

document.addEventListener('DOMContentLoaded', () => {
    renderSidebar();
    renderTopbar();
    startClock();
    initSidebarToggle();
    renderHeatmap('heatmap');
});