/* Утилиты и демо-данные */
function escapeHtml(s) {
  return String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}

const AVATAR_COLORS = ['#0d6efd', '#6610f2', '#d63384', '#fd7e14', '#20c997', '#198754', '#0dcaf0', '#6c757d'];
function avatarHtml(name, cls = '') {
  const parts = String(name).trim().split(/\s+/);
  const ini = ((parts[0] || '')[0] || '') + ((parts[1] || '')[0] || '');
  let hash = 0;
  for (const ch of name) hash = (hash * 31 + ch.charCodeAt(0)) % 997;
  const color = AVATAR_COLORS[hash % AVATAR_COLORS.length];
  return `<span class="avatar ${cls}" style="background:${color}" title="${escapeHtml(name)}">${escapeHtml(ini.toUpperCase())}</span>`;
}

const DEMO_PEOPLE = [
  { id: 1, first: 'Константин', last: 'Агафонов', group: '10 класс', email: 'k.agafonov@school.ru', phone: '+7 900 111-22-33', active: true, added: '01.09.2024' },
  { id: 2, first: 'Анна', last: 'Смирнова', group: '10 класс', email: 'a.smirnova@school.ru', phone: '+7 900 111-22-34', active: true, added: '01.09.2024' },
  { id: 3, first: 'Дмитрий', last: 'Козлов', group: '11 класс', email: 'd.kozlov@school.ru', phone: '+7 900 111-22-35', active: true, added: '02.09.2024' }
];

const STATUS_MAP = { present: { cls: 'success', label: 'Присутствует' }, late: { cls: 'warning', label: 'Опоздал' }, absent: { cls: 'danger', label: 'Отсутствует' }, out: { cls: 'secondary', label: 'Вышел' } };

const DEMO_ATTENDANCE = [
  { personId: 1, inTime: '08:28', outTime: null, status: 'present' },
  { personId: 2, inTime: '08:31', outTime: null, status: 'present' },
  { personId: 3, inTime: '09:05', outTime: null, status: 'late' }
];

function personById(id) { return DEMO_PEOPLE.find(p => p.id === id) || { first: 'Неизвестно', last: '', group: '—' }; }

function renderAttendanceRows(tbodyId, rows, withCheckbox = true) {
  const tbody = document.getElementById(tbodyId);
  if (!tbody) return;
  tbody.innerHTML = rows.map(r => {
    const p = personById(r.personId);
    const st = STATUS_MAP[r.status] || STATUS_MAP.absent;
    return `<tr>
      ${withCheckbox ? '<td><input type="checkbox" class="form-check-input row-check"></td>' : ''}
      <td>${avatarHtml(p.first + ' ' + p.last, 'avatar-sm')}</td>
      <td class="fw-semibold">${escapeHtml(p.first + ' ' + p.last)}</td>
      <td class="text-muted">${escapeHtml(p.group)}</td>
      <td>${r.inTime || '—'}</td>
      <td>${r.outTime || '—'}</td>
      <td><span class="badge bg-${st.cls}">${st.label}</span></td>
      <td class="text-nowrap"><button class="btn btn-sm btn-outline-primary"><i class="bi bi-pencil"></i></button> <button class="btn btn-sm btn-outline-danger"><i class="bi bi-trash"></i></button></td>
    </tr>`;
  }).join('');
}
