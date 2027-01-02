'use strict';
(() => {
  const picker = document.getElementById('uiLanguage');
  const key = 'kondream.uiLanguage';
  const messages = window.KonDreamMessages;
  const originals = new WeakMap();
  const attributes = ['aria-label','aria-description','placeholder','alt'];
  let language = 'zh-CN';
  const skip = 'script,style,pre,#log article,#historyList strong,.mem-item span,#importPreview pre,.example button,#uiLanguage,span[lang="ja"]';
  function translate(text) {
    if (language === 'zh-CN' || !/[一-龥]/.test(text)) return text;
    const ja = language === 'ja';
    const t = k => messages[k]?.[ja ? 1 : 0] ?? k;
    const value = text.trim();
    if (value.startsWith('发送失败：')) {
      const detail=value.slice('发送失败：'.length);
      const status=detail.match(/^(DeepSeek|Gemini) 请求失败（([0-9]+)）。$/);
      return (ja?'送信に失敗しました。':'Send failed. ') +
        (status?status[1]+' (HTTP '+status[2]+')':t(detail));
    }
    if (value.includes(' · ') && /线程|无水印|含水印|种子/.test(value)) {
      return value.split(/ *· */).map(k=>t(k).replace(' 线程',ja?' スレッド':' threads')
        .replace('种子 ',ja?'シード ':'Seed ')).join(' · ');
    }
    if (value.startsWith('GitHub 暂不可用')) return ja?'GitHub に接続できません。後ほど再試行してください。':'GitHub unavailable. Try again later.';
    const retry=value.match(/^连接中断，正在重试（(\d+\/\d+)）$/);
    if(retry)return (ja?'接続が切れました。再試行中':'Connection interrupted. Retrying')+' ('+retry[1]+')';
    if (Object.hasOwn(messages,value)) return text.replace(value,t(value));
    let m = value.match(/^(.+ · )?(\d+) (条消息|条|首|首可添加)$/);
    if (m) {
      const unit = m[3].startsWith('首') ? (ja?'曲':'tracks') : (ja?'件':'messages');
      return (m[1] || '') + m[2] + ' ' + unit + (m[3]==='首可添加'?(ja?'追加可能':' available'):'');
    }
    m = value.match(/^已切换至 (白上吹雪|大神澪|时乃空)(.*)$/);
    if (m) return (ja?t(m[1])+'に切り替えました':'Switched to '+t(m[1])) +
      (m[2] ? (ja?'（音声準備中）':' (voice loading)') : '');
    m = value.match(/^(.+)共 (\d+) 个字符。云端提炼会将所选内容和分批草稿发送给 (.+)，预计 (\d+) 次请求，可能产生费用。$/);
    if (m) return ja ? m[2]+'文字。選択内容と下書きを '+m[3]+' に送信します。約'+m[4]+'回のリクエストで料金が発生する場合があります。' :
      m[2]+' characters. Selected text and drafts will be sent to '+m[3]+'. About '+m[4]+' requests. Fees may apply.';
    m = value.match(/^发现 (v[\d.]+) · (补丁|完整包) ([\d.]+) MB/);
    if (m) return m[1]+' · '+(m[2]==='补丁'?(ja?'パッチ':'Patch'):(ja?'完全版':'Full package'))+' '+m[3]+' MB '+(ja?'別のフォルダーにインストールします。':'Installs separately. Your current copy is kept.');
    m = value.match(/^发现 (v[\d.]+)。Linux 版仅提供手动更新，请从发布页下载适合当前发行版的版本。$/);
    if (m) return ja
      ? m[1]+' Linux 版は手動更新のみです。配布ページから適合する版を入手してください。'
      : m[1]+' Linux updates are manual. Get a compatible version from the release page.';
    if (/^发现 v/.test(value)) return value.split('。')[0].replace('发现 ', '') + (ja?' 新版あり。配布ページをご覧ください。':' available. See the release page.');
    if (/^v[\d.]+ 已安装/.test(value)) return value.replace(/已安装。.*?exe。/,ja?'インストール済み。終了後、新しいフォルダーの KonDream.exe を起動してください。':'installed. Close the app and run KonDream.exe from the new folder. ');
    if (/^下载中 /.test(value)) return value.replace('下载中',ja?'ダウンロード中':'Downloading');
    if (/^正在提炼第 /.test(value)) return value.replace('正在提炼第',ja?'要約中':'Summarizing').replace(' 批…','…');
    if (/^全部加入歌单（/.test(value)) return t('全部加入歌单')+' ('+value.match(/\d+/)?.[0]+')';
    if (/^已(导入|将).+保存/.test(value)) return ja?'保存すると変更が反映されます。':'Select Save to apply changes.';
    if (/^正在导入/.test(value)) return ja?'追加中…':'Importing…';
    if (/^正在播放  *\//.test(value)) return value.replace('正在播放',t('正在播放'));
    if (/^重播第 /.test(value)) return value.replace('重播第',ja?'再生':'Replay').replace('句','');
    if (/^\d+% · 重置/.test(value)) return value.replace('重置',ja?'リセット':'Reset');
    return text;
  }
  // Keep the original per node so switching languages also restores dynamic labels.
  function render(node, attr = '') {
    if (attr && node.closest('span[lang="ja"],#importPreview pre')) return;
    const raw = attr ? node.getAttribute(attr) : node.data;
    if (!raw) return;
    const cache = originals.get(node) || {};
    const source = cache[attr]?.output === raw ? cache[attr].source : raw;
    const output = node.parentElement?.matches('#live2dAA option[value="off"]') && language !== 'zh-CN'
      ? (language === 'ja' ? 'オフ' : 'Off') : translate(source);
    if (source !== output || cache[attr]) {
      cache[attr] = {source,output};
      originals.set(node,cache);
    }
    if (output === raw) return;
    if (attr) node.setAttribute(attr,output);
    else node.data = output;
  }
  function visit(node) {
    if (node.nodeType === 3) {
      if (!node.parentElement?.closest(skip+',textarea')) render(node);
      return;
    }
    if (node.nodeType !== 1 || node.matches(skip)) return;
    for (const attr of attributes) if (node.hasAttribute(attr)) render(node,attr);
    for (const child of node.childNodes) visit(child);
  }
  function apply(lang) {
    if (!['zh-CN','en','ja'].includes(lang)) return;
    language = lang;
    document.documentElement.lang = lang;
    if (picker) picker.value = lang;
    visit(document.documentElement);
    window.dispatchEvent(new Event('kondream-language-change'));
  }
  const observer = new MutationObserver(records => {
    for (const r of records) {
      if (r.type === 'attributes') render(r.target,r.attributeName);
      else if (r.type === 'characterData') visit(r.target);
      else for (const node of r.addedNodes) visit(node);
    }
  });
  observer.observe(document.documentElement,{subtree:true,childList:true,characterData:true,attributeFilter:attributes});
  window.KonDreamLanguage = {apply,save(){
    try {localStorage.setItem(key,language);} catch {}
  }};
  picker?.addEventListener('change',()=>apply(picker.value));
  try {apply(localStorage.getItem(key)||'zh-CN');} catch {}
  if (!picker) {
    window.addEventListener('storage',e=>{if(e.key===key)apply(e.newValue);});
    fetch('/v1/prefs').then(r=>r.json()).then(p=>apply(p.ui_language)).catch(()=>{});
  }
})();
