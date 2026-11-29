/* Тема: инициализация при загрузке (без reload) */
(function () {
    var saved = localStorage.getItem('fa-theme') || 'light';
    document.documentElement.setAttribute('data-bs-theme', saved);
})();

/* Переключение темы БЕЗ перезагрузки страницы */
function toggleTheme() {
    var cur = document.documentElement.getAttribute('data-bs-theme');
    var next = cur === 'dark' ? 'light' : 'dark';
    localStorage.setItem('fa-theme', next);
    document.documentElement.setAttribute('data-bs-theme', next);
    
    /* Обновляем иконку в топбаре */
    var themeBtn = document.querySelector('[onclick="toggleTheme()"] i');
    if (themeBtn) {
        themeBtn.className = next === 'dark' ? 'bi bi-sun-fill' : 'bi bi-moon-stars-fill';
    }
    
    /* Перерисовываем графики в новых цветах */
    if (typeof initDashboardCharts === 'function') initDashboardCharts();
    if (typeof initAnalyticsCharts === 'function') initAnalyticsCharts();
    
    showToast('Тема: ' + (next === 'dark' ? 'тёмная' : 'светлая'), 'info');
}

function isDark() {
    return document.documentElement.getAttribute('data-bs-theme') === 'dark';
}