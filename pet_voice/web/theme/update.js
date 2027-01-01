'use strict';
(() => {
  const button = document.getElementById('updateBtn');
  const status = document.getElementById('updateStatus');
  const settings = document.getElementById('settings');
  const repo = document.querySelector('#repoLink a');
  const projectUrl = repo.href;
  const projectText = repo.textContent;
  let timer;
  let next = 'check';
  function show(result) {
    const {status: state, latest, message} = result;
    const linux = result.platform === 'linux';
    const busy = state === 'checking' || state === 'installing';
    const available = state === 'available' && !linux;
    const installed = state === 'installed' && !linux;
    const manual = state === 'manual' || (linux && (state === 'available' || state === 'installed'));
    if (available || manual) settings.classList.add('has-update');
    if (installed || state === 'current') settings.classList.remove('has-update');
    settings.setAttribute('aria-label', settings.classList.contains('has-update') ? '设置，有新版本' : '设置');
    repo.href = manual ? projectUrl + '/releases/latest' : projectUrl;
    repo.textContent = manual ? '最新发布页 ↗' : projectText;
    next = available ? 'install' : installed ? 'open' : 'check';
    button.disabled = busy;
    button.textContent = available ? '立即更新' : installed ? '打开目录' :
      state === 'installing' ? '更新中…' : state === 'checking' ? '检查中…' : '检查更新';
    if (available) {
      const mb = Math.max(0.1, result.size / 1048576).toFixed(1);
      status.textContent = '发现 ' + latest + ' · ' + (result.patch ? '补丁' : '完整包') +
        ' ' + mb + ' MB。将安装到新目录，保留当前版本。';
    } else if (installed) {
      status.textContent = latest + ' 已安装。关闭当前桌宠后，请从新目录运行 KonDream.exe。' + message;
    } else if (manual) {
      const detail = linux && state !== 'manual'
        ? 'Linux 版仅提供手动更新，请从发布页下载适合当前发行版的版本。'
        : message;
      status.textContent = '发现 ' + latest + '。' + detail;
    } else if (state === 'current') {
      status.textContent = '已是最新版本';
    } else {
      status.textContent = message || '正在检查更新…';
    }
    if (busy) timer = setTimeout(() => request(), 1000);
  }
  async function request(action) {
    clearTimeout(timer);
    button.disabled = true;
    try {
      const response = await fetch('/v1/update' + (action ? '/' + action : ''), action ? {
        method: 'POST', headers: {'Content-Type':'application/json', 'X-KonDream-Update':'1'}, body: '{}'
      } : {});
      if (!response.ok) throw new Error();
      show(await response.json());
    } catch {
      show({status:'error', message:'无法获取更新状态，请稍后重试'});
    }
  }
  button.addEventListener('click', () => request(next));
  request();
})();
