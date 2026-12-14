// Only served on the dedicated Storage origin. Authorization remains server-side.
function showStorage() {
  if (window.guardSession?.()?.state !== 'authorized') return;
  if (location.hash !== '#/storage') location.replace('#/storage');
}
window.guardSubscribe?.(() => setTimeout(showStorage, 0));
window.addEventListener('hashchange', showStorage);
window.addEventListener('popstate', showStorage);
window.addEventListener('load', showStorage);
showStorage();
