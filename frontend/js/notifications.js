/* ================== УВЕДОМЛЕНИЯ И ТОСТЫ ================== */
function showToast(message, type = 'success') {
  let holder = document.getElementById('toastHolder');
  if (!holder) {
    holder = document.createElement('div');
    holder.id = 'toastHolder';
    holder.className = 'toast-container position-fixed bottom-0 end-0 p-3';
    holder.style.zIndex = 2000;
    document.body.appendChild(holder);
  }
  const el = document.createElement('div');
  el.className = `toast align-items-center text-bg-${type} border-0`;
  el.style.transform = 'translateY(20px)'; el.style.opacity = '0'; el.style.transition = 'all 0.3s ease';
  el.innerHTML = `<div class="d-flex"><div class="toast-body">${message}</div>
    <button class="btn-close btn-close-white me-2 m-auto" data-bs-dismiss="toast"></button></div>`;
  holder.appendChild(el);
  new bootstrap.Toast(el, { delay: 3000 }).show();
  setTimeout(() => { el.style.transform = 'translateY(0)'; el.style.opacity = '1'; }, 10);
  el.addEventListener('hidden.bs.toast', () => el.remove());
}
