function chartColors() {
  const dark = document.documentElement.getAttribute('data-bs-theme') === 'dark';
  return {
    text: dark ? '#adb5bd' : '#6c757d',
    grid: dark ? 'rgba(255,255,255,.08)' : 'rgba(0,0,0,.06)',
    primary: '#0d6efd', success: '#198754', warning: '#ffc107', danger: '#dc3545', info: '#0dcaf0'
  };
}

function baseOptions(c) {
  return {
    responsive: true,
    maintainAspectRatio: false,
    plugins: {
      legend: { labels: { color: c.text, usePointStyle: true, boxWidth: 8 } },
      tooltip: { backgroundColor: 'rgba(0,0,0,.85)', padding: 10, cornerRadius: 8 }
    },
    scales: {
      x: { ticks: { color: c.text }, grid: { display: false } },
      y: { ticks: { color: c.text, precision: 0 }, grid: { color: c.grid }, beginAtZero: true }
    }
  };
}

/* Дашборд: неделя / круговая / динамика месяца */
function initDashboardCharts() {
  const c = chartColors();

  const week = document.getElementById('attendanceChart');
  if (week) {
    new Chart(week, {
      type: 'bar',
      data: {
        labels: ['Пн', 'Вт', 'Ср', 'Чт', 'Пт'],
        datasets: [
          { label: 'Пришли', data: [150, 145, 148, 142, 140], backgroundColor: c.success, borderRadius: 8, maxBarThickness: 26 },
          { label: 'Опоздали', data: [5, 8, 3, 10, 7], backgroundColor: c.warning, borderRadius: 8, maxBarThickness: 26 }
        ]
      },
      options: baseOptions(c)
    });
  }

  const pie = document.getElementById('statusPieChart');
  if (pie) {
    new Chart(pie, {
      type: 'doughnut',
      data: {
        labels: ['Присутствуют', 'Опоздали', 'Отсутствуют'],
        datasets: [{
          data: [140, 9, 7],
          backgroundColor: [c.success, c.warning, c.danger],
          borderWidth: 0, hoverOffset: 6
        }]
      },
      options: {
        responsive: true, maintainAspectRatio: false,
        cutout: '68%',
        plugins: { legend: { position: 'bottom', labels: { color: c.text, usePointStyle: true, boxWidth: 8 } } }
      }
    });
  }

  const month = document.getElementById('monthTrendChart');
  if (month) {
    new Chart(month, {
      type: 'line',
      data: {
        labels: ['1', '5', '10', '15', '20', '25', '30'],
        datasets: [{
          label: 'Посещаемость, %',
          data: [88, 91, 90, 94, 92, 95, 93],
          borderColor: c.primary,
          backgroundColor: 'rgba(13,110,253,.12)',
          fill: true, tension: .4, pointRadius: 4, pointHoverRadius: 6
        }]
      },
      options: baseOptions(c)
    });
  }
}

/* Аналитика: сравнение периодов + кластеры */
function initAnalyticsCharts() {
  const c = chartColors();

  const cmp = document.getElementById('compareChart');
  if (cmp) {
    new Chart(cmp, {
      type: 'bar',
      data: {
        labels: ['Пн', 'Вт', 'Ср', 'Чт', 'Пт'],
        datasets: [
          { label: 'Этот месяц', data: [150, 145, 148, 142, 140], backgroundColor: c.primary, borderRadius: 8, maxBarThickness: 24 },
          { label: 'Прошлый месяц', data: [138, 140, 136, 139, 132], backgroundColor: 'rgba(13,110,253,.25)', borderRadius: 8, maxBarThickness: 24 }
        ]
      },
      options: baseOptions(c)
    });
  }

  const cl = document.getElementById('clusterChart');
  if (cl) {
    new Chart(cl, {
      type: 'radar',
      data: {
        labels: ['Пунктуальность', 'Посещаемость', 'Ранние входы', 'Стабильность', 'Активность'],
        datasets: [
          { label: 'Кластер «Жаворонки»', data: [95, 98, 92, 88, 76], borderColor: c.success, backgroundColor: 'rgba(25,135,84,.18)', pointBackgroundColor: c.success },
          { label: 'Кластер «Совы»', data: [55, 82, 30, 60, 70], borderColor: c.warning, backgroundColor: 'rgba(255,193,7,.18)', pointBackgroundColor: c.warning }
        ]
      },
      options: {
        responsive: true, maintainAspectRatio: false,
        plugins: { legend: { labels: { color: c.text, usePointStyle: true, boxWidth: 8 } } },
        scales: { r: { angleLines: { color: c.grid }, grid: { color: c.grid }, pointLabels: { color: c.text }, ticks: { display: false } } }
      }
    });
  }

  const dyn = document.getElementById('dynamicsChart');
  if (dyn) {
    new Chart(dyn, {
      type: 'line',
      data: {
        labels: ['Сен', 'Окт', 'Ноя', 'Дек', 'Янв', 'Фев', 'Мар'],
        datasets: [{
          label: 'Средняя посещаемость, %',
          data: [86, 89, 91, 88, 92, 94, 93],
          borderColor: c.info, backgroundColor: 'rgba(13,202,240,.15)',
          fill: true, tension: .4, pointRadius: 4
        }]
      },
      options: baseOptions(c)
    });
  }
}

document.addEventListener('DOMContentLoaded', () => {
  initDashboardCharts();
  initAnalyticsCharts();
});