'use strict';
const el=id=>document.getElementById(id), dialog=document.querySelector('dialog');
const activeTheme=()=>window.KonDreamTheme?.get?.()||null;
const defaultTheme=()=>window.KonDreamTheme?.get?.('fubuki')||null;
const activeImportCopy=target=>{
  const theme=activeTheme()||defaultTheme();
  const map=theme?.importCopy||{};
  return map[target]||map.character||map.fubuki||map.user||{};
};
const MAX_SAVED_MESSAGES=200;
let transcript=[], transcriptStart=0, conversationId=newConversationId(), busy=false, modelWarming=false, playback=null;
let providerEnv={deepseek:false,gemini:false}, providerSavedState={deepseek:'unknown',gemini:'unknown'};
let providerStorage={available:false,message:''}, providerMigration={required:false,message:''};
const sessionKeys={deepseek:'',gemini:''};
function newConversationId(){
  const prefix=window.KonDreamTheme?.convPrefix?.(activeCharId())||'c_';
  return prefix+Date.now().toString(36)+'_'+Math.random().toString(36).slice(2,8);
}
async function saveTranscript(keyHeader,key){
  if(!transcript.length)return;
  // The server keeps the latest messages. start counts the older ones left out.
  const dropped=Math.max(0,transcript.length-MAX_SAVED_MESSAGES);
  const start=transcriptStart+dropped,messages=transcript.slice(dropped),total=start+messages.length;
  const conv_id=conversationId,character=activeCharId();
  try{
    const saved=await fetch('/chat/history/'+conv_id,{
      method:'PUT',
      headers:{'Content-Type':'application/json'},
      body:JSON.stringify({character,start,messages}),
    });
    if(!saved.ok)throw Error('history');
    if(total>=20&&total%20===0){
      const headers={'Content-Type':'application/json'};
      if(key&&keyHeader)headers[keyHeader]=key;
      fetch('/chat/memory/summarize',{
        method:'POST',
        headers,
        body:JSON.stringify({conv_id,model:el('choice').value,character,start,messages}),
      }).catch(()=>{});
    }
  }catch{
    if(conversationId===conv_id)showSaveToast('对话未保存，请检查本机服务和磁盘权限。');
  }
}
function renderConversation(conv){
  cancelPendingNewChat();
  stop();window.avatarView?.reset();
  conversationId=conv.id;
  transcript=Array.isArray(conv.messages)?conv.messages:[];
  transcriptStart=conv.start||0;
  el('log').replaceChildren();
  for(const m of transcript){
    add(m.text,m.role==='user',m.role==='pet'?(m.speech||false):false);
  }
  notice('');
}
function belongsToActiveChar(item){
  if(!item)return false;
  const charId=activeCharId();
  if(item.character)return item.character===charId;
  const inferred=window.KonDreamTheme?.inferCharFromId?.(item.id)||'fubuki';
  return inferred===charId;
}
async function loadLatestHistory(){
  try{
    const res=await fetch('/chat/history?character='+encodeURIComponent(activeCharId()));
    if(!res.ok)return false;
    const data=await res.json();
    const first=(data.items||[]).find(belongsToActiveChar);
    if(!first)return false;
    const detail=await fetch('/chat/history/'+first.id);
    if(!detail.ok)return false;
    const conv=await detail.json();
    if(!belongsToActiveChar(conv)||!conv.messages?.length)return false;
    renderConversation(conv);
    return true;
  }catch{return false}
}
function formatTime(ts){
  if(!ts)return '';
  const d=new Date(ts*1000);
  return `${d.getMonth()+1}/${d.getDate()} ${String(d.getHours()).padStart(2,'0')}:${String(d.getMinutes()).padStart(2,'0')}`;
}
const IMPORT_ROLE_NAMES={user:'user',human:'user',you:'user',me:'user',用户:'user',assistant:'pet',model:'pet',pet:'pet',ai:'pet',白上:'pet',狐:'pet',宠物:'pet'};
function importedRole(value){
  const key=String(value??'').trim().toLowerCase();
  if(Object.hasOwn(IMPORT_ROLE_NAMES,key))return IMPORT_ROLE_NAMES[key];
  const aliases=activeTheme()?.importRoleAliases;
  if(Array.isArray(aliases)&&aliases.some(a=>String(a).toLowerCase()===key))return 'pet';
  return null;
}
function importedText(value){
  if(typeof value==='string')return value;
  if(Array.isArray(value))return value.map(importedText).filter(Boolean).join('\n');
  if(!value||typeof value!=='object')return '';
  if(Array.isArray(value.parts))return value.parts.map(part=>typeof part==='string'?part:importedText(part?.text??part)).filter(Boolean).join('\n');
  for(const key of ['text','content','body']){
    if(value[key]!==undefined){const text=importedText(value[key]);if(text)return text}
  }
  return '';
}
function parseImport(source,format){
  const speakers=new Map();
  function add(name,text){
    name=String(name??'').trim();text=text.trim();
    if(!name||!text)return;
    if(!speakers.has(name))speakers.set(name,[]);
    speakers.get(name).push(text);
  }
  function record(value){
    if(!value||typeof value!=='object')return;
    if(Array.isArray(value))return value.forEach(record);
    if(value.mapping){
      const path=[],seen=new Set();
      for(let id=value.current_node;id&&value.mapping[id]&&!seen.has(id);id=value.mapping[id].parent){
        seen.add(id);path.push(value.mapping[id]);
      }
      (path.length?path.reverse():Object.values(value.mapping)).forEach(node=>record(node?.message));
      return;
    }
    if(Array.isArray(value.messages))return record(value.messages);
    const m=typeof value.message==='object'&&value.message||value;
    const role=m.role??m.author?.role;
    if(/^(system|developer|tool)$/i.test(role)||m.metadata?.is_visually_hidden_from_conversation)return;
    const sender=m.sender?.nickname??m.sender?.name??m.sender??m.from??m.author?.name??role;
    if(typeof sender==='string')add(sender,importedText(m.text??m.content??m.body??m.message));
  }
  source=source.trim();
  if(!source)return speakers;
  if(format==='json'||format==='jsonl'||(!format&&/^(\{|\[\s*\{)/.test(source))){
    try{
      if(format==='jsonl')source.split(/\r?\n/).filter(line=>line.trim()).forEach(line=>record(JSON.parse(line)));
      else record(JSON.parse(source));
    }catch{throw Error('JSON 格式有误，请检查文件。')}
    if(!speakers.size)throw Error('未找到带发言人和正文的消息。');
    return speakers;
  }
  // QQ exports put the sender after a date and time, above the message.
  const header=/^\[?\d{4}[-/.]\d{1,2}[-/.]\d{1,2}\s+\d{1,2}:\d{2}(?::\d{2})?\]?\s+(.+)$/;
  const lines=source.split(/\r?\n/),qq=lines.some(line=>header.test(line.trim()));
  let name='',body=[];
  for(const raw of lines){
    const line=raw.trim();
    const match=qq?line.match(header):line.match(/^([^：:\n]{1,80})[：:]\s*(.*)$/);
    if(match){
      add(name,body.join('\n'));
      name=match[1];body=[match[2]||''];
    }else if(name)body.push(raw);
  }
  if(name)add(name,body.join('\n'));
  else add('个人介绍',source);
  return speakers;
}
// Reserve space for 600 escaped characters of rolling draft and the JSON envelope.
function importBatches(messages){
  const encoder=new TextEncoder(),batches=[];
  let batch=[],size=0;
  for(const text of messages){
    const chars=Array.from(text);
    for(let i=0;i<chars.length;i+=1800){
      const part=chars.slice(i,i+1800).join('');
      const bytes=encoder.encode(JSON.stringify(part)).length+1;
      if(size+bytes>12000||batch.length===400){batches.push(batch);batch=[];size=0}
      batch.push(part);size+=bytes;
    }
  }
  if(batch.length)batches.push(batch);
  return batches;
}
function setImportStatus(text, state=''){
  const status=el('memoryImportStatus');status.textContent=text;
  delete status.dataset.error;delete status.dataset.success;
  if(state)status.dataset[state]='true';
}
function renderMemoryEntry(m){
  const li=document.createElement('li');
  const wrap=document.createElement('div');wrap.className='mem-item';
  const cid=String(m.conv_id||'');
  const owner=window.KonDreamTheme?.memoryOwner?.(cid)||null;
  if(owner||cid.startsWith('import_')){
    const isChar=Boolean(owner);
    const tag=document.createElement('em');
    tag.className='mem-tag '+(isChar?'is-fubuki':'is-user');
    tag.textContent=owner?(owner.memTagLabel||owner.name):'关于我';
    wrap.append(tag);
  }
  const span=document.createElement('span');span.textContent=m.text||'';
  wrap.append(span);
  const del=document.createElement('button');del.type='button';del.className='hist-del';del.textContent='删除';
  del.onclick=()=>{
    historyPending.deletedMems.push(m.id);
    li.remove();
    if(!el('memoryList').children.length)el('memoryEmpty').hidden=false;
  };
  li.append(wrap,del);return li;
}
async function loadMemoryList(){
  const memList=el('memoryList'),memEmpty=el('memoryEmpty');
  memList.replaceChildren();memEmpty.hidden=true;
  try{
    const mRes=await fetch('/chat/memory?character='+encodeURIComponent(activeCharId()));
    const mems=mRes.ok?(await mRes.json()).items||[]:[];
    if(!mems.length)memEmpty.hidden=false;
    for(const m of mems)memList.append(renderMemoryEntry(m));
  }catch{memEmpty.hidden=false}
}
let historyPending={deletedConvs:[],deletedMems:[]},historyCommitted=false;
let settingsSnapshot=null,settingsCommitted=false;
function syncDisplaySettingsUI(){
  const cur=window.avatarView?.getDisplaySettings?.();
  let fps=cur?.fps,aa=cur?.antialias;
  if(fps===undefined||aa===undefined){
    try{
      if(fps===undefined){
        const rawFps=localStorage.getItem('kondream.avatarFps');
        fps=rawFps!==null&&['0','30','50','60','120'].includes(rawFps)?Number(rawFps):60;
      }
      if(aa===undefined)aa=localStorage.getItem('kondream.avatarAA')!=='off';
    }catch{
      if(fps===undefined)fps=60;
      if(aa===undefined)aa=true;
    }
  }
  if(el('live2dFps'))el('live2dFps').value=String(fps);
  if(el('live2dAA'))el('live2dAA').value=aa?'on':'off';
}
function captureSettingsSnapshot(){
  settingsSnapshot={
    language:el("uiLanguage").value,
    choice:el('choice').value,
    inference:el('inference').value,
    voiceSteps:el('voiceSteps').value,
    voiceVolume,
    uiVolume:window.uiSfx?.getVolume?.() ?? Number(el('uiVolume')?.value||55),
    live2dFps:el('live2dFps')?.value ?? '60',
    live2dAA:el('live2dAA')?.value ?? 'on',
  };
  settingsCommitted=false;
}
function restoreSettingsSnapshot(){
  if(!settingsSnapshot)return;
  const s=settingsSnapshot;
  window.KonDreamLanguage.apply(s.language);
  el('choice').value=s.choice;
  el('inference').value=s.inference;
  voiceOptions.syncSteps?.(s.voiceSteps);
  el('voiceSteps').value=s.voiceSteps;
  el('key').value='';
  if(el('live2dFps'))el('live2dFps').value=s.live2dFps;
  if(el('live2dAA'))el('live2dAA').value=s.live2dAA;
  voiceVolume=s.voiceVolume;
  syncVolumeUI();
  if(playback?.gain)playback.gain.gain.value=voiceVolume;
  window.uiSfx?.setVolume?.(s.uiVolume,true);
  syncProviderUI();
}
async function openHistory(){
  const list=el('historyList'), empty=el('historyEmpty');
  historyPending={deletedConvs:[],deletedMems:[]};
  historyCommitted=false;
  list.replaceChildren();empty.hidden=true;
  resetMemoryImport();
  el('historyDialog').showModal();
  await loadMemoryList();
  try{
    const res=await fetch('/chat/history?character='+encodeURIComponent(activeCharId()));
    const items=(res.ok?(await res.json()).items||[]:[]).filter(belongsToActiveChar);
    if(!items.length){empty.hidden=false;return}
    for(const item of items){
      const li=document.createElement('li');
      const openBtn=document.createElement('button');
      openBtn.type='button';openBtn.className='hist-open'+(item.id===conversationId?' active':'');
      const title=document.createElement('strong');title.textContent=item.title;
      const meta=document.createElement('small');meta.textContent=`${formatTime(item.updated_at)} · ${item.count} 条消息`;
      openBtn.append(title,meta);
      openBtn.onclick=async()=>{
        if(busy)return;
        try{
          const detail=await fetch('/chat/history/'+item.id);
          if(detail.ok){
            renderConversation(await detail.json());
            el('historyDialog').close();
            playResumeLine();
          }
        }catch{}
      };
      const delBtn=document.createElement('button');
      delBtn.type='button';delBtn.className='hist-del';delBtn.textContent='删除';
      delBtn.onclick=()=>{
        historyPending.deletedConvs.push(item.id);
        li.remove();
        if(!list.children.length)empty.hidden=false;
      };
      li.append(openBtn,delBtn);list.append(li);
    }
  }catch{empty.hidden=false}
}
const sourceBox=el('importSource'),speaker=el('importSpeaker'),build=el('memoryImportBuild');
const localDraft=el('importLocal'),draftBox=el('importDraft'),preview=el('importPreview');
let speakers=new Map(),batches=[],operation=null,readVersion=0,sourceFormat='',importTarget='user';
function syncImportTargetUI(){
  const copy=activeImportCopy(importTarget);
  for(const btn of [el('importTargetUser'),el('importTargetFubuki')]){
    const on=btn.dataset.target===importTarget;
    btn.classList.toggle('active',on);
    btn.setAttribute('aria-selected',String(on));
  }
  el('importDesc').textContent=copy.desc||'';
  sourceBox.placeholder=copy.placeholder||'';
  sourceBox.setAttribute('aria-label',copy.aria||'');
  el('personalLabel').textContent=copy.personal||'';
  el('speakerLabel').textContent=copy.speaker||'';
  el('importReviewLabel').textContent=copy.review||'';
}
function setImportTarget(target){
  const normalized=target==='user'?'user':'character';
  if(operation||importTarget===normalized)return;
  importTarget=normalized;
  syncImportTargetUI();
  if(normalized==='character'&&sourceBox.value.trim())el('personalOnly').checked=true;
  readSource(sourceFormat);
}
for(const btn of [el('importTargetUser'),el('importTargetFubuki')]){
  btn.onclick=()=>setImportTarget(btn.dataset.target);
}
function lockImport(controller){
  operation=controller;
  for(const control of [sourceBox,speaker,el('personalOnly'),localDraft,el('memoryImportPick'),el('importSave'),draftBox,el('importTargetUser'),el('importTargetFubuki')])control.disabled=!!controller;
  build.disabled=!!controller||!batches.length;
  el('importStop').hidden=!controller;
}
function selectSpeaker(){
  const copy=activeImportCopy(importTarget);
  const messages=speakers.get(speaker.value)||[];
  batches=importBatches(messages);
  const text=messages.join('\n');
  preview.hidden=!text;preview.open=false;preview.querySelector('pre').textContent=text;
  localDraft.hidden=!text||Array.from(text).length>600;
  build.disabled=!text;
  el('importReview').hidden=true;draftBox.value='';
  if(!text){setImportStatus(speakers.size?copy.chooseHint:'支持 JSON、JSONL、TXT 和 Markdown，最大 5 MB。');return}
  const model=el('choice').selectedOptions[0].textContent;
  const label=el('speakerRow').hidden?copy.wholeLabel:'已选 '+messages.length+' 条。';
  setImportStatus(label+'共 '+Array.from(text).length+' 个字符。云端提炼会将所选内容和分批草稿发送给 '+model+'，预计 '+batches.length+' 次请求，可能产生费用。');
}
function readSource(format){
  const copy=activeImportCopy(importTarget);
  sourceFormat=format;
  speakers=new Map();speaker.replaceChildren();el('speakerRow').hidden=true;
  selectSpeaker();
  try{
    if(new Blob([sourceBox.value]).size>5*1024*1024)throw Error('内容不能超过 5 MB。');
    if(el('personalOnly').checked&&sourceBox.value.trim())speakers.set('个人介绍', [sourceBox.value.trim()]);
    else speakers=parseImport(sourceBox.value,format);
    if(!speakers.size){if(sourceBox.value.trim())throw Error('没有识别到有效发言。');return}
    speaker.add(new Option(copy.choose,''));
    for(const [name,items] of speakers)speaker.add(new Option(name+' · '+items.length+' 条',name));
    const names=[...speakers.keys()];
    el('speakerRow').hidden=names.length===1&&names[0]==='个人介绍';
    if(el('speakerRow').hidden)speaker.value=names[0];
    else if(importTarget==='user'&&names.every(n=>importedRole(n))&&names.filter(n=>importedRole(n)==='user').length===1)
      speaker.value=names.find(n=>importedRole(n)==='user');
    else if(importTarget==='character'&&names.every(n=>importedRole(n))&&names.filter(n=>importedRole(n)==='pet').length===1)
      speaker.value=names.find(n=>importedRole(n)==='pet');
    selectSpeaker();
  }catch(e){setImportStatus(e.message,'error')}
}
function resetMemoryImport(){
  readVersion++;operation?.abort();lockImport(null);
  syncImportTargetUI();
  el('personalOnly').checked=false;sourceBox.value='';el('memoryImportFile').value='';el('memoryImportName').textContent='尚未选择文件';
  readSource();
}
function reviewDraft(text){
  draftBox.value=text;el('importReview').hidden=false;
  setImportStatus('请核对下方草稿，确认保存后才会写入记忆。');
  el('importReview').scrollIntoView({block:'nearest'});
}
async function buildImportedMemory(){
  if(operation||!batches.length)return;
  const copy=activeImportCopy(importTarget);
  const provider=currentProvider(),key=activeKey(provider),model=el('choice').value;
  if(!hasStoredKey(provider)&&!key){setImportStatus('请先在设置中配置当前模型的 API Key。','error');return}
  const header=provider==='gemini'?'X-Gemini-Key':'X-DeepSeek-Key';
  const controller=new AbortController();lockImport(controller);
  el('importReview').hidden=true;
  let draft='';
  try{
    const charId=activeCharId();
    const apiTarget=importTarget==='user'?'user':'character';
    for(const [index,messages] of batches.entries()){
      setImportStatus('正在提炼第 '+(index+1)+' / '+batches.length+' 批…');
      const result=await post('/chat/memory/import',{model,messages,draft,target:apiTarget,character:charId},key?{[header]:key}:{},controller.signal);
      if(controller.signal.aborted)return;
      if(typeof result.draft!=='string')throw Error('请重启本机聊天服务后重试。');
      draft=result.draft;
    }
    if(draft)reviewDraft(draft);
    else setImportStatus(copy.empty);
  }catch(e){if(operation===controller)setImportStatus(controller.signal.aborted?'已停止，未保存记忆。':e.message,'error')}
  finally{if(operation===controller)lockImport(null)}
}
el('importSave').onclick=async()=>{
  const copy=activeImportCopy(importTarget);
  const text=draftBox.value.trim();
  if(!text||Array.from(text).length>600){setImportStatus('请填写 1 至 600 字的记忆。','error');return}
  const controller=new AbortController();lockImport(controller);el('importStop').hidden=true;
  try{
    const charId=activeCharId();
    const apiTarget=importTarget==='user'?'user':'character';
    await post('/chat/memory/confirm',{text,target:apiTarget,character:charId});
    if(operation!==controller)return;
    resetMemoryImport();setImportStatus(copy.saved,'success');
    await loadMemoryList();
  }catch(e){if(operation===controller)setImportStatus(e.message,'error')}
  finally{if(operation===controller)lockImport(null)}
};
function currentProvider(){return el('choice').value.startsWith('gemini-')?'gemini':'deepseek'}
function activeKey(provider){return el('key').value.trim()||sessionKeys[provider]}
function hasStoredKey(provider){return providerEnv[provider]||providerSavedState[provider]==='present'}
// Clean up any legacy plaintext keys from browser localStorage.
try{localStorage.removeItem('pet_deepseek_key');localStorage.removeItem('pet_gemini_key')}catch{}
async function persistKey(p,remember){
  const input=el('key');
  const val=input.value.trim();
  if(remember&&!val)return;
  try{
    const response=remember
      ?await fetch('/chat/key',{method:'POST',signal:AbortSignal.timeout(20000),
        headers:{'Content-Type':'application/json'},body:JSON.stringify({provider:p,key:val})})
      :await fetch('/chat/key/'+p,{method:'DELETE',signal:AbortSignal.timeout(35000)});
    const result=await response.json().catch(()=>({}));
    const detail=typeof result.detail==='string'?result.detail:'';
    if(response.status===503){
      providerStorage={available:false,message:detail};
      if(remember){
        sessionKeys[p]=val;
        providerSavedState[p]='unknown';
        input.value='';
        return;
      }
    }
    const confirmed=remember?result.saved===true:result.saved===false&&result.confirmed===true;
    if(!response.ok||!confirmed)throw Error(detail||(remember?'无法安全保存密钥。':'无法确认密钥已清除。'));
    providerSavedState[p]=remember?'present':'absent';
    if(remember){
      providerStorage={available:true,message:''};
      input.value='';
    }
    sessionKeys[p]='';
  }catch(err){
    providerSavedState[p]='unknown';
    throw err;
  }finally{
    syncProviderUI();
  }
}
function syncKeyStorageStatus(){
  const status=el('keyStorageStatus'), fallback=el('keyStorageFallback');
  if(status){
    if(providerMigration.required)status.textContent=providerMigration.message||'检测到 Windows DPAPI 密钥文件；原文件已保留，请重新输入密钥或配置环境变量。';
    else status.textContent=providerStorage.available?'系统安全密钥库可用；保存的密钥由系统保护。':(providerStorage.message||'系统安全密钥库不可用。');
  }
  if(fallback)fallback.hidden=Boolean(providerStorage.available);
}
function syncProviderUI(){
  const provider=currentProvider(), gemini=provider==='gemini';
  el('keyLabel').textContent=gemini?'Gemini API Key':'DeepSeek API Key';
  const link=el('keyLink');
  link.href=gemini?'https://aistudio.google.com/apikey':'https://platform.deepseek.com/api_keys';
  link.textContent=gemini?'前往 Google AI Studio 获取密钥 ↗':'前往 DeepSeek 获取密钥 ↗';
  const hasEnv=Boolean(providerEnv[provider]);
  const saved=providerSavedState[provider]==='present';
  const inSession=Boolean(sessionKeys[provider]);
  const badge=el('keyBadge');
  badge.textContent=inSession?'仅本页会话':hasEnv?'环境变量':saved?'已加密保存':providerSavedState[provider]==='unknown'?'未确认':'未配置';
  badge.classList.toggle('ok',hasEnv||saved||inSession);
  el('key').placeholder=(hasEnv||saved||inSession)?'留空即用，粘贴新密钥可覆盖':'粘贴密钥，点完成自动安全保存';
  syncKeyStorageStatus();
}
function syncSendState(){
  const btn=el('send');
  btn.disabled=busy||modelWarming;
  btn.ariaDescription=modelWarming?'语音模型预热中，请稍候…':'';
}
const lastPick={};
let newChatToken=0, newChatTimer=null;
function cancelPendingNewChat(){
  newChatToken++;
  if(newChatTimer){
    clearTimeout(newChatTimer);
    newChatTimer=null;
  }
  el('log')?.classList.remove('is-clearing');
}
function interactionText(line){
  const lang=document.documentElement.lang;
  return (lang==='ja'?line.ja:lang==='en'?line.en:null)||line.zh;
}
function pickLineIndex(key,list){
  let idx=Math.floor(Math.random()*list.length);
  if(list.length>1&&idx===lastPick[key])idx=(idx+1)%list.length;
  return idx;
}
function playTransientSpeech(key,list,{think=false,fade=true,fromUserGesture=false,revealOnStart=false,minStartAt=0,enterClass=''}={}){
  if(!Array.isArray(list)||!list.length)return;
  const idx=pickLineIndex(key,list);
  const line=list[idx];
  // A cancelled or skipped synthesis must not consume a first-outfit greeting.
  const showLine=()=>{
    lastPick[key]=idx;
    const row=add(line.zh,false,line.ja,line);
    if(enterClass)row.classList.add(enterClass);
    return row;
  };
  if(busy||modelWarming||!bootedUI){
    if(!fade){
      if(modelWarming&&bootedUI&&!busy){
        const token=newChatToken;
        setTimeout(()=>{
          if(token!==newChatToken||busy||pendingCharSwitch)return;
          showLine();
        },160);
      }else{
        showLine();
      }
    }
    return;
  }
  let row=null, bubble=null;
  const ensureRow=()=>{
    if(!row){
      row=showLine();
      bubble=row.firstElementChild;
      if(fade) transientTimers.set(row,null);
    }
    return row;
  };
  const p=prepare();
  p.fromUserGesture=Boolean(fromUserGesture);
  if(minStartAt>0)p.minStartAt=minStartAt;
  if(!revealOnStart){
    ensureRow();
    if(bubble?.classList.contains('speakable')){
      p.bubble=bubble;
      bubble.classList.add('is-synthesizing');
      bubble.setAttribute('aria-pressed','true');
      bubble.ariaDescription='正在生成日语语音，点击可取消';
    }
  }
  if(think)window.avatarView?.think();
  p.onStart=()=>{
    ensureRow();
    if(bubble?.classList.contains('speakable'))p.bubble=bubble;
  };
  p.onFail=()=>{
    if(!fade&&!row)ensureRow();
    else if(fade&&row)scheduleFade(row,2600);
  };
  p.onAutoplayBlocked=()=>{
    ensureRow();
    if(fade)scheduleFade(row,2600);
    queueAutoplayRetry(line,fade?row:null,{bubble});
  };
  if(line.pose)p.pose=line.pose;
  speak(line.ja,p,interactionText(line));
}
window.addEventListener('outfit-changed',()=>{
  const theme=activeTheme();
  const outfitId=window.avatarView?.getBounds()?.file?.split('/').pop().split('.')[0];
  const specific=theme?.outfitLines?.[outfitId];
  const key=specific?`outfit:${theme.id}:${outfitId}`:'outfit';
  let lines=theme?.outfitChangeLines||[];
  if(specific)lines=lastPick[key]===undefined?[specific]:[specific,...lines];
  playTransientSpeech(key,lines,{think:false,fade:true,fromUserGesture:true,revealOnStart:true});
});
window.addEventListener('avatar-touched',e=>{
  const part=e.detail?.part;
  const map=activeTheme()?.touchLines||{};
  const lines=map[part]||map.body;
  if(lines&&!busy&&!playback)playTransientSpeech('touch:'+part,lines,{think:false,fade:true,fromUserGesture:true,revealOnStart:true});
});
function playResumeLine(){
  playTransientSpeech('resume',activeTheme()?.resumeChatLines||[],{think:true,fade:true,fromUserGesture:true});
}
let pendingAutoGreet=null, bootedUI=false, voiceReady=false, activeEngine=null, pollTimer=null, bootRevealTimer=null, syncWakeSentFor=null;
const MIN_SPLASH_MS=600, MAX_BOOT_WAIT_MS=5000, BOOT_SAFETY_TIMEOUT_MS=180000, SWITCH_POLL_MS=180, WARMING_POLL_MS=450, IDLE_POLL_MS=4000;
const bootStartedAt=Date.now();
const prefetchSentAt=new Map();
function prefetchCharacter(charId){
  if(!charId||charId===activeCharId())return;
  const now=Date.now(), last=prefetchSentAt.get(charId)||0;
  if(now-last<30000)return;
  prefetchSentAt.set(charId,now);
  fetch('/v1/prefetch?character='+encodeURIComponent(charId),{
    method:'POST',
    headers:{'Content-Type':'application/json'},
    body:'{}',
  }).catch(()=>{});
}
const mainCard=document.querySelector('main');
// Only temporary rows are registered. A replay owns the row until it stops.
const transientTimers=new WeakMap();
function cancelFade(row){
  if(!transientTimers.has(row))return;
  clearTimeout(transientTimers.get(row));
  row.classList.remove('fade-out');
  transientTimers.set(row,null);
}
function scheduleFade(row,delay=1000){
  if(!transientTimers.has(row))return;
  cancelFade(row);
  transientTimers.set(row,setTimeout(()=>{
    if(!row.isConnected)return;
    row.classList.add('fade-out');
    transientTimers.set(row,setTimeout(()=>row.remove(),320));
  },delay));
}
function queueAutoplayRetry(line,row,{bubble=null}={}){
  const retryCharId=activeCharId();
  const retry=e=>{
    document.removeEventListener('pointerdown',retry,true);
    document.removeEventListener('keydown',retry,true);
    if(activeCharId()!==retryCharId||busy||modelWarming||pendingCharSwitch||playback||(row&&!row.isConnected))return;
    if(e?.target?.closest?.('.speakable, button, summary, a, input[type="file"], dialog'))return;
    const p=prepare();
    p.fromUserGesture=true;
    const targetBubble=bubble||(row?.firstElementChild?.classList.contains('speakable')?row.firstElementChild:null);
    if(targetBubble&&targetBubble.isConnected){
      p.bubble=targetBubble;
      targetBubble.classList.add('is-synthesizing');
      targetBubble.setAttribute('aria-pressed','true');
      targetBubble.ariaDescription='正在生成日语语音，点击可取消';
    }
    cancelFade(row);
    speak(line.ja,p,interactionText(line));
  };
  document.addEventListener('pointerdown',retry,true);
  document.addEventListener('keydown',retry,true);
}
function tryAutoGreet(){
  if(!pendingAutoGreet||!bootedUI||mainCard?.classList.contains('booting')||busy||pendingCharSwitch||(playback&&!playback.done))return;
  if(!voiceReady||pendingAutoGreet.charId!==activeCharId())return;
  const target=pendingAutoGreet;
  pendingAutoGreet=null;
  const theme=activeTheme()||defaultTheme();
  if(target.isWelcomeBack){
    playTransientSpeech('welcomeBack:'+target.charId,theme?.welcomeBackLines||[],{think:false,fade:true,fromUserGesture:false});
  }else{
    const line=theme?.greeting;
    if(!line)return;
    const p=prepare();
    p.fromUserGesture=false;
    const firstBubble=target.row?.firstElementChild||el('log').querySelector('article.pet > div.speakable');
    if(firstBubble&&firstBubble.classList.contains('speakable')){
      p.bubble=firstBubble;
      firstBubble.classList.add('is-synthesizing');
      firstBubble.setAttribute('aria-pressed','true');
      firstBubble.ariaDescription='正在生成日语语音，点击可取消';
    }
    p.onAutoplayBlocked=()=>queueAutoplayRetry(line,null,{fade:false,bubble:firstBubble});
    speak(line.ja,p,interactionText(line));
  }
}
let bootMinElapsed=false, bootEngineDone=false, bootSafetyTimer=null;
function setBootStatus(text){
  const node=el('bootStatus');
  if(node&&text)node.textContent=text;
}
function maybeRevealUI(){
  if(!bootedUI&&bootMinElapsed&&bootEngineDone)revealUI(voiceReady);
}
async function revealUI(ready){
  if(bootedUI)return;
  bootedUI=true;
  clearTimeout(bootRevealTimer);
  clearTimeout(bootSafetyTimer);
  bootRevealTimer=null;
  bootSafetyTimer=null;
  setBootStatus('正在进入主界面…');
  const charId=activeCharId();
  const restored=await loadLatestHistory();
  mainCard?.classList.remove('booting');
  const g=(activeTheme()||defaultTheme())?.greeting;
  if(restored){
    pendingAutoGreet={charId,isWelcomeBack:true,row:null};
  }else{
    let firstRow=el('log').querySelector('article.pet');
    if(!firstRow&&g)firstRow=add(g.zh,false,g.ja,g);
    pendingAutoGreet={charId,isWelcomeBack:false,row:firstRow};
  }
  if(ready)tryAutoGreet();
}
bootRevealTimer=setTimeout(()=>{bootMinElapsed=true;maybeRevealUI();},Math.max(0,MIN_SPLASH_MS-(Date.now()-bootStartedAt)));
bootSafetyTimer=setTimeout(()=>revealUI(voiceReady),BOOT_SAFETY_TIMEOUT_MS);
async function pollVoiceStatus(){
  clearTimeout(pollTimer);
  let delay=(pendingCharSwitch||!bootedUI)?SWITCH_POLL_MS:IDLE_POLL_MS;
  try{
    const res=await fetch('/health');
    if(res.ok){
      const data=await res.json();
      if(data.engine)activeEngine=data.engine;
      voiceOptions.setEngines(data.engines);
      const desiredChar=activeCharId();
      const charMatched=!data.character||data.character===desiredChar;
      if(!pendingCharSwitch&&data.status==='ready'&&!charMatched&&!busy&&!playback){
        if(!bootedUI)setBootStatus('正在切换角色语音引擎…');
        if(syncWakeSentFor!==desiredChar){
          syncWakeSentFor=desiredChar;
          modelWarming=true;
          syncSendState();
          post('/v1/wake?engine='+encodeURIComponent(voiceOptions.engine.value)+'&character='+encodeURIComponent(desiredChar),{})
            .catch(()=>{syncWakeSentFor=null;});
        }
        delay=SWITCH_POLL_MS;
      }else{
        if(charMatched)syncWakeSentFor=null;
        voiceReady=data.status==='ready'&&charMatched;
        const warming=data.status==='loading'||data.status==='warming'||data.status==='releasing';
        if(!bootedUI){
          if(data.status==='loading')setBootStatus('正在加载语音模型…');
          else if(data.status==='warming')setBootStatus('正在预热语音引擎…');
          else if(data.status==='releasing')setBootStatus('正在切换语音引擎…');
          else if(data.status==='ready'&&charMatched){
            setBootStatus('引擎已就绪，正在进入主界面…');
            bootEngineDone=true;
            maybeRevealUI();
          }else if(data.status==='error'||data.status==='idle'){
            bootEngineDone=true;
            maybeRevealUI();
          }
        }
        if(warming&&!pendingCharSwitch&&bootedUI)delay=WARMING_POLL_MS;
        if(warming!==modelWarming){
          modelWarming=warming;
          syncSendState();
        }
        if(pendingCharSwitch&&pendingCharSwitch.wakeSent){
          if((data.status==='ready'&&(!data.character||data.character===pendingCharSwitch.id))||data.status==='error'){
            finishCharSwitch();
            delay=IDLE_POLL_MS;
          }
        }
        if(bootedUI&&data.status==='ready'&&charMatched&&!pendingCharSwitch)tryAutoGreet();
      }
    }
  }catch{
    if(!bootedUI&&bootMinElapsed){
      bootEngineDone=true;
      maybeRevealUI();
    }
  }
  pollTimer=setTimeout(pollVoiceStatus,delay);
}
const volumeKey='pet_voice_volume';
let voiceVolume=1;
try{
  const savedVol=Number(localStorage.getItem(volumeKey) ?? 1);
  if(Number.isFinite(savedVol)&&savedVol>=0&&savedVol<=1.5)voiceVolume=savedVol;
}catch{}
function syncVolumeUI(){
  const pct=Math.round(voiceVolume*100);
  el('volume').value=String(pct);
  el('volumeVal').textContent=pct+'%';
  el('volume').style.setProperty('--level',pct/150*100+'%');
}
const voiceOptions=configureVoiceSteps(el('voiceSteps'));
function makeWaiting(){
  const row=document.createElement('article'), bubble=document.createElement('div');
  row.className='pet';
  bubble.setAttribute('aria-label','正在运行');
  const dots=document.createElement('span');
  dots.className='typing';dots.setAttribute('aria-hidden','true');dots.innerHTML='<i></i><i></i><i></i>';
  bubble.append(dots);
  row.append(bubble);el('log').append(row);el('log').scrollTop=el('log').scrollHeight;return row;
}
function notice(text,isError=false){
  const n=el('notice');
  n.textContent=text;
  n.classList.toggle('error',Boolean(isError&&text));
  n.ariaDescription=isError&&text?'点击关闭提示':'';
}
async function post(url,data,headers={},signal){
  const res=await fetch(url,{method:'POST',headers:{'Content-Type':'application/json',...headers},body:JSON.stringify(data),signal});
  if((res.status===404||res.status===405)&&url.startsWith('/chat/memory/')){
    throw Error('当前本机服务不支持此操作。请重启桌宠服务，保留本页后重试。');
  }
  const result=await res.json();
  if(url==='/chat/send'&&res.status===422&&Array.isArray(result.detail)&&
     result.detail.some(error=>error.loc?.[1]==='language')){
    throw Error('当前本机服务不支持此操作。请重启桌宠服务，保留本页后重试。');
  }
  if(!res.ok) throw Error(typeof result.detail==='string'?result.detail:'请求失败，请检查设置或缩短消息。');
  return result;
}
function clearBubbleState(p){
  const b=p?.bubble;
  if(!b)return;
  b.classList.remove('is-playing','is-paused','is-loading','is-synthesizing');
  b.setAttribute('aria-pressed','false');
  b.ariaDescription='点击播放日语语音';
}
const bubbleRenderers=new WeakMap();
window.addEventListener('kondream-language-change',()=>{
  for(const bubble of el('log').querySelectorAll('article.pet > div')){
    bubbleRenderers.get(bubble)?.();
  }
});
function messageText(message){
  return message.role==='pet' && document.documentElement.lang==='ja' && message.speech
    ? message.speech : message.text;
}
function add(text,user=false,read=false,line=null){
  const row=document.createElement('article'), bubble=document.createElement('div');
  row.className=user?'user':'pet'; bubble.textContent=text; row.append(bubble);
  if(read){
    bubble.classList.add('speakable');
    bubble.setAttribute('role','button');
    bubble.setAttribute('aria-pressed','false');
    bubble.tabIndex=0;
    bubble.ariaDescription='点击播放日语语音';
    const renderBubble=()=>{
      const lang=document.documentElement.lang;
      const display=line?interactionText(line):messageText({role:'pet',text,speech:read});
      if(bubble.textContent!==display)bubble.textContent=display;
      const hint=lang==='ja'?'（クリックで再生・停止）':lang==='en'?' (Click to play or stop Japanese audio)':'（点击播放或停止日语语音）';
      bubble.setAttribute('aria-label',display+hint);
    };
    bubbleRenderers.set(bubble,renderBubble);
    renderBubble();
    const toggle=()=>{
      if(playback && playback.bubble===bubble){
        window.uiSfx?.play('tap');
        stop(false,true);
        return;
      }
      if(busy||modelWarming)return;
      window.uiSfx?.play('tap');
      const p=prepare();
      p.fromUserGesture=true;
      p.bubble=bubble;
      cancelFade(row);
      bubble.classList.add('is-loading');
      bubble.setAttribute('aria-pressed','true');
      bubble.ariaDescription='点击取消语音准备';
      speak(read,p,bubble.textContent);
    };
    bubble.onclick=()=>{if(!window.getSelection()?.toString())toggle()};
    bubble.onkeydown=e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();toggle()}};
  }
  el('log').append(row);el('log').scrollTop=el('log').scrollHeight;return row;
}
function stop(soft=false,smoothReset=false){
  cancelPendingNewChat();
  const p=playback;if(!p)return;
  p.done=true;playback=null;p.cancel.abort();p.waiting?.remove();p.waiting=null;
  clearBubbleState(p);
  window.avatarView?.reset(soft===true||smoothReset===true?2000:0);
  window.bgmPlayer?.duck(false);
  p.ctx?.close().catch(()=>{});
  if(p.id)fetch('/v1/turns/'+p.id,{method:'DELETE'}).catch(()=>{});
  notice('');
  scheduleFade(p.bubble?.parentElement);
}
function prepare(){
  stop();
  const p=playback={cancel:new AbortController()};
  // Resume during the send gesture, before waiting for the cloud reply.
  try{
    p.ctx=new AudioContext();
    p.ready=p.ctx.resume().then(()=>true,()=>false);
    p.engine=voiceOptions.engine.value;
    p.character=activeCharId();
    p.wake=post('/v1/wake?engine='+encodeURIComponent(p.engine)+'&character='+encodeURIComponent(p.character),{},{},p.cancel.signal).catch(e=>({error:e.message}));
  }catch{p.ready=Promise.resolve(false)}
  return p;
}
async function* audioEvents(response){
  const reader=response.body.pipeThrough(new TextDecoderStream()).getReader();
  let tail='';
  try{
    while(true){
      const {done,value}=await reader.read();
      if(done)break;
      const rows=(tail+value).split('\n');
      tail=rows.pop();
      for(const row of rows)if(row.trim())yield JSON.parse(row);
    }
    if(tail.trim())yield JSON.parse(tail);
  }finally{reader.releaseLock()}
}
async function speak(text,p,reply){
  const signal=p.cancel.signal;
  if(playback!==p)return;
  try{
    notice('正在准备日语语音，首次加载模型可能需要几分钟…');
    const wake=await p.wake;
    if(!wake||wake.error)throw Error(wake?.error||'语音服务不可用。');
    const steps=Number(el('voiceSteps').value);
    for(let n=0;;n++){
      const h=await (await fetch('/health',{signal})).json();
      if(h.status==='ready'&&(!h.character||!p.character||h.character===p.character)){
        break;
      }
      if(h.status==='error'||n>1200)throw Error('语音引擎未就绪，请检查语音台。');
      await new Promise(r=>setTimeout(r,150));
    }
    notice('正在生成语音…');
    const turn=await post('/v1/turns',{text:text.replace(/[<>\[\]*#`]/g,''),steps,engine:p.engine},{},signal);
    p.id=turn.id;
    const res=await fetch(turn.stream,{signal});
    if(!res.ok)throw Error('本轮已结束。');
    const clips=[];
    let count, next=0, activeSources=0, streamDone=false, receivedAudio=0;
    for await(const event of audioEvents(res)){
      if(event.type==='error')throw Error(event.message);
      if(event.type==='done')count=event.count;
      if(event.type!=='audio')continue;
      signal.throwIfAborted();
      const bytes=Uint8Array.fromBase64 ? Uint8Array.fromBase64(event.wav_base64)
        : Uint8Array.from(atob(event.wav_base64),c=>c.charCodeAt(0));
      const audio=await p.ctx.decodeAudioData(bytes.buffer);
      signal.throwIfAborted();
      if(playback!==p)return;
      if(!p.started){
        if(p.minStartAt){
          const remain=p.minStartAt-performance.now();
          if(remain>0){
            await new Promise(r=>setTimeout(r,remain));
            signal.throwIfAborted();
            if(playback!==p)return;
          }
        }
        if(!p.fromUserGesture&&p.ctx.state==='suspended'){
          if(p.onAutoplayBlocked){const cb=p.onAutoplayBlocked;stop();cb();return;}
          throw Error('浏览器未允许自动播放。');
        }
        if(!await Promise.race([p.ready,new Promise(r=>setTimeout(()=>r(false),1500))]) ||
            p.ctx.state!=='running'){
          if(p.onAutoplayBlocked){const cb=p.onAutoplayBlocked;stop();cb();return;}
          throw Error('浏览器未允许自动播放。');
        }
        if(playback!==p)return;
        const gain=p.ctx.createGain();
        gain.gain.value=voiceVolume;
        gain.connect(p.ctx.destination);
        p.gain=gain;
        p.waiting?.remove();p.waiting=null;
        p.started=true;
        window.bgmPlayer?.duck(true);
        p.onStart?.();
        if(p.bubble){
          p.bubble.classList.remove('is-loading','is-synthesizing','is-paused');
          p.bubble.classList.add('is-playing');
          p.bubble.setAttribute('aria-pressed','true');
          p.bubble.ariaDescription='点击停止日语语音';
        }
        window.avatarView?.react(reply,{ctx:p.ctx,clips},p.pose||null);
        notice('');
      }
      const startAt=Math.max(next,p.ctx.currentTime+.02);
      next=startAt+audio.duration;
      clips.push({start:startAt,end:next,mouth:event.mouth,hz:event.mouth_hz});
      const source=p.ctx.createBufferSource();
      source.buffer=audio;source.connect(p.gain);
      activeSources++;
      source.onended=()=>{
        activeSources--;
        if(streamDone&&activeSources<=0&&playback===p)stop(true);
      };
      source.start(startAt);
      receivedAudio++;
    }
    if(!receivedAudio||(count!==undefined&&receivedAudio!==count))throw Error('语音生成未完成。');
    streamDone=true;
    if(activeSources<=0&&playback===p)stop(true);
  }catch(e){
    if(playback===p){const failCb=p.onFail;stop();failCb?.();notice(e.message+' 可点击气泡重试。',true)}
  }
}
function reset(isNewChat=false){
  stop();window.avatarView?.reset();
  conversationId=newConversationId();transcript=[];transcriptStart=0;
  el('message').value='';
  notice('');
  if(!isNewChat){
    el('log').replaceChildren();
    if(bootedUI){
      const theme=activeTheme()||defaultTheme();
      if(theme?.greeting)add(theme.greeting.zh,false,theme.greeting.ja,theme.greeting);
    }
    return;
  }
  if(!bootedUI){
    el('log').replaceChildren();
    return;
  }
  const token=++newChatToken;
  const clickedAt=performance.now();
  const theme=activeTheme()||defaultTheme();
  const reduceMotion=Boolean(window.matchMedia?.('(prefers-reduced-motion: reduce)')?.matches);
  const clearMs=(el('log').childElementCount>0&&!reduceMotion)?180:0;
  if(clearMs>0)el('log').classList.add('is-clearing');
  const runNewChat=()=>{
    if(token!==newChatToken||busy||pendingCharSwitch)return;
    newChatTimer=null;
    el('log').replaceChildren();
    el('log').classList.remove('is-clearing');
    playTransientSpeech('newChat',theme?.newChatLines||[],{
      think:true,
      fade:false,
      fromUserGesture:true,
      revealOnStart:true,
      minStartAt:reduceMotion?0:clickedAt+380,
      enterClass:'bubble-enter-slow',
    });
    if(playback&&!playback.started&&!playback.waiting){
      playback.waiting=makeWaiting();
    }
  };
  if(clearMs>0)newChatTimer=setTimeout(runNewChat,clearMs);
  else runNewChat();
}
async function send(){
  const input=el('message'),text=input.value.trim(),provider=currentProvider(),key=activeKey(provider);
  if(!text||busy||modelWarming)return;
  if(!hasStoredKey(provider)&&!key){syncProviderUI();syncDisplaySettingsUI();captureSettingsSnapshot();dialog.showModal();return}
  if(key&&!/^[!-~]+$/.test(key)){notice('密钥格式不正确。',true);return}
  window.uiSfx?.play('tap_big');
  stop();busy=true;input.readOnly=true;notice('');
  for(const id of ['send','historyBtn','clear','characterBtn','settings'])el(id).disabled=true;
  window.avatarView?.think();
  const voice=prepare();
  voice.fromUserGesture=true;
  const sent=add(text,true);input.value='';const waiting=makeWaiting();
  try{
    let messages=[...transcript.slice(-6).map(messageText),text];
    while(messages.length>1&&new TextEncoder().encode(JSON.stringify(messages)).length>4000)messages.splice(0,2);
    const keyHeader=provider==='gemini'?'X-Gemini-Key':'X-DeepSeek-Key';
    const {reply,speech}=await post('/chat/send',{messages,language:({en:'en_ja',ja:'ja'})[document.documentElement.lang]||'zh_ja',model:el('choice').value,character:activeCharId()},
      key?{[keyHeader]:key}:{});
    transcript.push({role:'user',text},{role:'pet',text:reply,...(speech?{speech}:{})});
    saveTranscript(keyHeader,key);
    let row=null;
    const revealReply=()=>{
      if(row)return row;
      waiting.remove();
      row=add(reply,false,speech);
      return row;
    };
    if(voice && playback===voice && speech){
      voice.waiting=waiting;
      voice.onStart=()=>{
        const r=revealReply();
        const b=r?.firstElementChild;
        if(b?.classList.contains('speakable'))voice.bubble=b;
      };
      voice.onAutoplayBlocked=()=>{
        const r=revealReply();
        queueAutoplayRetry({zh:reply,ja:speech},null,{fade:false,bubble:r?.firstElementChild||null});
      };
      await speak(speech,voice,reply);
      if(!row){
        revealReply();
        if(!playback)window.avatarView?.react(reply);
      }
    }else{
      if(voice && playback===voice){
        stop();
        notice('未收到有效日语台词，本轮仅显示文字。');
      }
      revealReply();
      if(!playback)window.avatarView?.react(reply);
    }
  }catch(e){
    stop();window.avatarView?.reset();sent.remove();waiting.remove();input.value=text;notice('发送失败：'+e.message,true);
  }finally{
    busy=false;input.readOnly=false;for(const id of ['historyBtn','clear','characterBtn','settings'])el(id).disabled=false;syncSendState();
    input.focus();
  }
}
syncVolumeUI();
el('volume').oninput=()=>{
  voiceVolume=Number(el('volume').value)/100;
  syncVolumeUI();
  if(playback?.gain)playback.gain.gain.value=voiceVolume;
};
function bindVolumeWheel(container,slider){
  if(!container||!slider)return;
  container.addEventListener('wheel',e=>{
    if(e.ctrlKey||slider.disabled||!e.deltaY)return;
    e.preventDefault();
    const step=Number(slider.step)||5;
    const min=Number(slider.min)||0;
    const max=Number(slider.max)||100;
    const cur=Number(slider.value);
    const dir=e.deltaY<0?1:-1;
    const next=Math.max(min,Math.min(max,Math.round((cur+dir*step)/step)*step));
    if(next!==cur){
      slider.value=String(next);
      slider.dispatchEvent(new Event('input',{bubbles:true}));
    }
  },{passive:false});
}
for(const row of document.querySelectorAll('.volume-row')){
  bindVolumeWheel(row,row.querySelector('input[type="range"]'));
}
bindVolumeWheel(el('bgmVolPop'),el('miniBgmVolume'));
let saveToastHideTimer=null,saveToastOutTimer=null;
function showSaveToast(text='保存成功'){
  const toast=el('saveToast');
  if(!toast)return;
  clearTimeout(saveToastHideTimer);
  clearTimeout(saveToastOutTimer);
  toast.textContent=text;
  toast.hidden=false;
  toast.classList.remove('is-visible');
  void toast.offsetWidth;
  toast.classList.add('is-visible');
  saveToastHideTimer=setTimeout(()=>{
    toast.classList.remove('is-visible');
    saveToastOutTimer=setTimeout(()=>{toast.hidden=true;},260);
  },1800);
}
window.showSaveToast=showSaveToast;
el('historyBtn').onclick=openHistory;
el('historyClose').onclick=async()=>{
  const saveBtn=el('historyClose');
  saveBtn.disabled=true;
  try{
    const convs=[...historyPending.deletedConvs];
    const mems=[...historyPending.deletedMems];
    historyPending={deletedConvs:[],deletedMems:[]};
    for(const cid of convs){
      try{
        await fetch('/chat/history/'+cid,{method:'DELETE'});
        if(cid===conversationId)reset();
      }catch{}
    }
    for(const mid of mems){
      try{await fetch('/chat/memory/'+mid,{method:'DELETE'});}catch{}
    }
    historyCommitted=true;
    el('historyDialog').close();
    showSaveToast('保存成功');
  }finally{saveBtn.disabled=false;}
};
el('historyDialog').addEventListener('close',()=>{
  if(!historyCommitted)historyPending={deletedConvs:[],deletedMems:[]};
  historyCommitted=false;
  resetMemoryImport();
});
el('memoryImportPick').onclick=()=>el('memoryImportFile').click();
el('memoryImportFile').onchange=async e=>{
  const file=e.target.files[0];if(!file)return;
  resetMemoryImport();const version=readVersion;
  el('memoryImportName').textContent=file.name;
  try{
    if(file.size>5*1024*1024)throw Error('文件不能超过 5 MB。');
    const text=await file.text();if(version!==readVersion)return;
    sourceBox.value=text;readSource(file.name.split('.').pop().toLowerCase());
  }catch(error){if(version===readVersion)setImportStatus(error.message,'error')}
};
sourceBox.oninput=()=>{readVersion++;el('memoryImportName').textContent='手动输入';readSource()};
el('personalOnly').onchange=()=>readSource(sourceFormat);
speaker.onchange=selectSpeaker;
localDraft.onclick=()=>reviewDraft(preview.querySelector('pre').textContent);
el('importStop').onclick=()=>operation?.abort();
build.onclick=buildImportedMemory;
el('choice').onchange=()=>{el('key').value='';syncProviderUI()};
el('settings').onclick=()=>{
  el('settingsError').hidden=true;
  syncProviderUI();
  syncDisplaySettingsUI();
  const st=el('tuiStatus');
  if(st){st.textContent='';st.classList.remove('is-err');}
  el('memory').textContent='释放后下次朗读会重新加载，聊天记录保留。';
  captureSettingsSnapshot();
  dialog.showModal();
};
dialog.addEventListener('close',()=>{
  if(!settingsCommitted)restoreSettingsSnapshot();
  settingsCommitted=false;
  settingsSnapshot=null;
});
el('release').onclick=async()=>{
  el('release').disabled=true;
  el('memory').textContent='正在释放…';
  try{
    await post('/v1/release',{});
    el('memory').textContent='模型已释放。下次朗读会重新加载。';
  }catch(e){el('memory').textContent=e.message}
  finally{el('release').disabled=false}
};
el('forget').onclick=async()=>{
  const provider=currentProvider(), input=el('key'), error=el('settingsError');
  input.value='';
  sessionKeys[provider]='';
  error.hidden=true;
  try{await persistKey(provider,false)}catch(err){
    error.textContent=err.message;
    error.hidden=false;
  }
  input.focus();
};
const settingsForm=dialog.querySelector('form');
dialog.addEventListener('cancel',e=>{
  if(settingsForm.inert)e.preventDefault();
});
settingsForm.onsubmit=async e=>{
  e.preventDefault();
  const error=el('settingsError');
  if(el('apply').disabled)return;
  error.hidden=true;
  const closeButton=settingsForm.querySelector('.dlg-close');
  closeButton.disabled=true;
  settingsForm.inert=true;
  el('apply').disabled=true;
  try{
    const provider=currentProvider();
    if(el('key').value.trim()){
      try{
        await persistKey(provider,true);
      }catch(err){
        error.textContent=err.name==='TimeoutError'?'保存密钥超时，请重试。':
          err instanceof TypeError||err instanceof SyntaxError?'无法保存密钥，请检查本机服务后重试。':err.message;
        error.hidden=false;
        return;
      }
    }
    syncProviderUI();
    const nextModel=el('choice').value;
    const nextEngine=voiceOptions.engine.value;
    const nextSteps=Number(el('voiceSteps').value)||24;
    const nextVoiceVol=Math.round(voiceVolume*100);
    const nextUiVol=el('uiVolume')?Number(el('uiVolume').value):55;
    const nextFps=Number(el('live2dFps')?.value ?? 60);
    const nextAA=(el('live2dAA')?.value ?? 'on')!=='off';
    try{
      const response=await fetch('/v1/prefs',{
        method:'PUT',
        signal:AbortSignal.timeout(10000),
        headers:{'Content-Type':'application/json'},
        body:JSON.stringify({
          ui_language:el("uiLanguage").value,
          chat_model:nextModel,
          engine:nextEngine,
          voice_steps:nextSteps,
          voice_volume:nextVoiceVol,
          ui_volume:nextUiVol,
          live2d_fps:nextFps,
          live2d_aa:nextAA,
        }),
      });
      if(!response.ok)throw Error();
      const saved=await response.json();
      if(saved.ui_language!==el('uiLanguage').value)throw Error();
    }catch{
      error.textContent='设置保存失败，请检查本机服务和磁盘权限后重试。';
      error.hidden=false;
      return;
    }
    try{
      localStorage.setItem('kondream.chatModel',nextModel);
      localStorage.setItem('kondream.voiceEngine',nextEngine);
      localStorage.setItem('kondream.voiceSteps',String(nextSteps));
      localStorage.setItem(volumeKey,String(voiceVolume));
    }catch{}
    if(el('uiVolume'))window.uiSfx?.setVolume?.(nextUiVol,true);
    if(el('live2dFps')||el('live2dAA')){
      window.avatarView?.applyDisplaySettings?.({fps:nextFps,antialias:nextAA});
    }
    window.KonDreamLanguage.save();
    settingsCommitted=true;
    dialog.dataset.sound='tap_big';dialog.close();notice('');showSaveToast('保存成功');el('message').focus();
    if(activeEngine&&nextEngine!==activeEngine){
      stop();
      activeEngine=nextEngine;
      voiceReady=false;
      modelWarming=true;
      syncSendState();
      post('/v1/wake?engine='+nextEngine+'&character='+encodeURIComponent(activeCharId()),{})
        .then(()=>pollVoiceStatus())
        .catch(err=>{modelWarming=false;syncSendState();notice('切换引擎失败：'+err.message,true);});
    }
  }finally{
    settingsForm.inert=false;
    closeButton.disabled=false;
    el('apply').disabled=false;
  }
};
el('message').onkeydown=e=>{if(e.key==='Enter'&&!e.shiftKey&&!e.isComposing){e.preventDefault();send()}};
const keychain=document.querySelector('.binder-keychain');
if(keychain){
  const jiggle=()=>{keychain.classList.remove('is-jiggling');void keychain.offsetWidth;keychain.classList.add('is-jiggling');window.uiSfx?.play('binder')};
  keychain.onclick=jiggle;
  keychain.onkeydown=e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();jiggle()}};
  keychain.onanimationend=e=>{if(e.animationName==='strap-jiggle')keychain.classList.remove('is-jiggling')};
}
el('send').onclick=send;
el('clear').onclick=()=>{
  if(busy)return;
  reset(true);
  el('message').focus();
};
el('notice').onclick=()=>notice('');
// Multi-character theme switcher & showcase interaction
function activeCharId(){return window.KonDreamTheme?window.KonDreamTheme.getId():'fubuki';}
let fubukiOutfitBackup=null, fubukiOutfitHandler=null, fubukiOutfitValue='';
function syncOutfitForTheme(theme){
  const outfitSel=el('outfit');
  if(!outfitSel||!theme)return;
  if(theme.live2dAvailable){
    if(fubukiOutfitBackup&&fubukiOutfitBackup.length){
      outfitSel.replaceChildren(...fubukiOutfitBackup.map(o=>new Option(o.label,o.value)));
      if(fubukiOutfitValue)outfitSel.value=fubukiOutfitValue;
      outfitSel.onchange=fubukiOutfitHandler;
      outfitSel.disabled=false;
      fubukiOutfitBackup=null;
    }
    return;
  }
  if(!fubukiOutfitBackup&&outfitSel.options.length){
    fubukiOutfitBackup=Array.from(outfitSel.options).map(o=>({label:o.textContent,value:o.value}));
    fubukiOutfitValue=outfitSel.value;
    fubukiOutfitHandler=outfitSel.onchange;
  }
  const presets=Array.isArray(theme.outfits)&&theme.outfits.length?theme.outfits:[{name:'默认',label:'默认'}];
  outfitSel.replaceChildren(...presets.map(o=>new Option(o.label||o.name,o.name)));
  outfitSel.disabled=false;
  outfitSel.onchange=()=>{
    playTransientSpeech('outfit',theme.outfitChangeLines||[],{think:false,fade:true});
  };
}
const charShowcase=el('charShowcase');
if(charShowcase){
  const boop=()=>{
    const card=charShowcase.querySelector('.char-showcase-card');
    if(card){
      card.classList.remove('is-boop');
      void card.offsetWidth;
      card.classList.add('is-boop');
    }
    window.dispatchEvent(new CustomEvent('avatar-touched',{detail:{part:'body'}}));
  };
  charShowcase.onclick=boop;
  charShowcase.onkeydown=e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();boop()}};
}
const charDialog=el('characterDialog');
const charGrid=el('characterGrid');
let selectedCharDraft=null;
let previewWipeTimer=null;
function setCharDialogPreview(nextId,animate=true){
  if(!charDialog||!nextId)return;
  const prevId=charDialog.dataset.preview||nextId;
  clearTimeout(previewWipeTimer);
  if(!animate||prevId===nextId){
    charDialog.classList.remove('is-preview-wiping');
    charDialog.dataset.prevPreview=nextId;
    charDialog.dataset.preview=nextId;
    return;
  }
  charDialog.classList.remove('is-preview-wiping');
  charDialog.dataset.prevPreview=prevId;
  charDialog.dataset.preview=nextId;
  void charDialog.offsetWidth;
  charDialog.classList.add('is-preview-wiping');
  previewWipeTimer=setTimeout(()=>{
    previewWipeTimer=null;
    charDialog.classList.remove('is-preview-wiping');
    charDialog.dataset.prevPreview=nextId;
  },860);
}
function renderCharacterCards(){
  if(!charGrid||!window.KonDreamTheme)return;
  const themes=window.KonDreamTheme.list();
  charGrid.replaceChildren();
  for(const t of themes){
    const btn=document.createElement('button');
    btn.type='button';
    btn.className='char-card'+(t.id===selectedCharDraft?' is-selected':'');
    btn.dataset.charId=t.id;
    btn.setAttribute('role','radio');
    btn.setAttribute('aria-checked',String(t.id===selectedCharDraft));
    const art=document.createElement('div');
    art.className='char-art';
    const img=document.createElement('img');
    img.src=t.cardThin;
    img.alt=t.name;
    art.append(img);
    if(t.id===selectedCharDraft){
      const badge=document.createElement('span');
      badge.className='char-badge';
      badge.textContent=t.id===window.KonDreamTheme.getId()?'当前使用':'已选中';
      art.append(badge);
    }
    const group=document.createElement('span');
    group.className='char-group';
    group.textContent=t.sub;
    const name=document.createElement('strong');
    name.className='char-name';
    name.textContent=t.name;
btn.append(art,group,name);
    btn.onclick=()=>{
      if(selectedCharDraft!==t.id){
        selectedCharDraft=t.id;
        setCharDialogPreview(t.id,true);
        prefetchCharacter(t.id);
        renderCharacterCards();
      }
    };
    charGrid.append(btn);
  }
}
el('characterBtn')?.addEventListener('click',()=>{
  if(!charDialog||!window.KonDreamTheme)return;
  selectedCharDraft=window.KonDreamTheme.getId();
  setCharDialogPreview(selectedCharDraft,false);
  renderCharacterCards();
  charDialog.showModal();
});
el('characterCancel')?.addEventListener('click',()=>charDialog?.close());
let pendingCharSwitch=null;
function finishCharSwitch(toastText){
  const cur=pendingCharSwitch;
  if(!cur||cur.finishing)return;
  cur.finishing=true;
  clearTimeout(cur.safetyTimer);
  const waitMs=Math.max(0,600-(Date.now()-cur.startedAt));
  setTimeout(()=>{
    if(pendingCharSwitch!==cur)return;
    pendingCharSwitch=null;
    mainCard?.classList.remove('booting');
    showSaveToast(toastText||('已切换至 '+cur.name));
    tryAutoGreet();
  },waitMs);
}
el('characterApply')?.addEventListener('click',()=>{
  if(!charDialog||!window.KonDreamTheme||!selectedCharDraft)return;
  const prevId=window.KonDreamTheme.getId();
  const nextTheme=window.KonDreamTheme.set(selectedCharDraft);
  charDialog.dataset.sound='tap_big';
  charDialog.close();
  if(prevId!==nextTheme.id){
    cancelPendingNewChat();
    if(pendingCharSwitch)clearTimeout(pendingCharSwitch.safetyTimer);
    clearTimeout(pollTimer);
    pendingAutoGreet=null;
    const sw={
      id:nextTheme.id,
      name:nextTheme.name,
      wakeSent:false,
      startedAt:Date.now(),
      safetyTimer:setTimeout(()=>{
        if(pendingCharSwitch===sw)finishCharSwitch('已切换至 '+sw.name+'（语音引擎仍在加载）');
      },90000),
    };
    pendingCharSwitch=sw;
    mainCard?.classList.add('booting');
    syncImportTargetUI();
    syncOutfitForTheme(nextTheme);
    voiceReady=false;
    modelWarming=true;
    syncSendState();
    if(bootedUI&&!busy){
      stop();
      conversationId=newConversationId();
      transcript=[];
      transcriptStart=0;
      el('log').replaceChildren();
      notice('');
      const switchId=nextTheme.id;
      loadLatestHistory().then(restored=>{
        if(activeCharId()!==switchId||busy)return;
        if(restored){
          pendingAutoGreet={charId:switchId,isWelcomeBack:true,row:null};
        }else{
          reset(false);
          const firstRow=el('log').querySelector('article.pet');
          pendingAutoGreet={charId:switchId,isWelcomeBack:false,row:firstRow};
        }
        if(voiceReady&&!pendingCharSwitch)tryAutoGreet();
      });
    }
    post('/v1/wake?engine='+encodeURIComponent(voiceOptions.engine.value)+'&character='+encodeURIComponent(nextTheme.id),{})
      .then(res=>{
        if(pendingCharSwitch!==sw)return;
        if(res&&res.status==='ready'&&(!res.character||res.character===sw.id)){
          voiceReady=true;
          modelWarming=false;
          syncSendState();
          finishCharSwitch();
          pollTimer=setTimeout(pollVoiceStatus,IDLE_POLL_MS);
        }else{
          sw.wakeSent=true;
          pollVoiceStatus();
        }
      })
      .catch(err=>{
        if(pendingCharSwitch===sw){
          modelWarming=false;
          syncSendState();
          notice('切换角色语音失败：'+err.message,true);
          finishCharSwitch('已切换至 '+sw.name);
        }
      });
  }
});
window.addEventListener('kondream-character-change',e=>{
  const theme=e.detail||activeTheme();
  if(!theme)return;
  syncImportTargetUI();
  syncOutfitForTheme(theme);
});
window.addEventListener('avatar-outfits-ready',()=>{
  const theme=activeTheme();
  if(theme&&!theme.live2dAvailable)syncOutfitForTheme(theme);
});
if(activeTheme()&&!activeTheme().live2dAvailable){
  syncOutfitForTheme(activeTheme());
}
el('openTui')?.addEventListener('click',async()=>{
  const btn=el('openTui'),st=el('tuiStatus');
  if(!btn||btn.disabled)return;
  btn.disabled=true;
  if(st){st.textContent='正在打开…';st.classList.remove('is-err');}
  try{
    await post('/v1/open-tui',{});
    if(st){st.textContent='已打开监控 TUI';st.classList.remove('is-err');}
  }catch(err){
    if(st){st.textContent='打开失败：'+err.message;st.classList.add('is-err');}
    notice('打开 TUI 失败：'+err.message,true);
  }finally{
    setTimeout(()=>{btn.disabled=false;},1200);
  }
});
try{
  const savedModel=localStorage.getItem('kondream.chatModel');
  if(savedModel&&Array.from(el('choice').options).some(o=>o.value===savedModel)){
    el('choice').value=savedModel;
  }
}catch{}
async function hydratePrefsFromServer(){
  try{
    const res=await fetch('/v1/prefs');
    if(!res.ok)return;
    const p=await res.json();
    if(!p||typeof p!=='object')return;
    if(!dialog.open)window.KonDreamLanguage.apply(p.ui_language);
    if(p.character&&window.KonDreamTheme&&!pendingCharSwitch&&p.character!==window.KonDreamTheme.getId()){
      window.KonDreamTheme.set(p.character);
      // The ID made at page load names the previous character.
      if(!transcript.length)conversationId=newConversationId();
    }
    if(typeof p.chat_model==='string'&&Array.from(el('choice').options).some(o=>o.value===p.chat_model)){
      el('choice').value=p.chat_model;
      try{localStorage.setItem('kondream.chatModel',p.chat_model);}catch{}
      syncProviderUI();
    }
    if(p.engine==='rust'||p.engine==='cpu'){
      voiceOptions.engine.value=p.engine;
      try{localStorage.setItem('kondream.voiceEngine',p.engine);}catch{}
    }
    if(typeof p.voice_steps==='number'){
      voiceOptions.syncSteps?.(String(p.voice_steps));
      try{localStorage.setItem('kondream.voiceSteps',String(p.voice_steps));}catch{}
    }
    if(typeof p.voice_volume==='number'&&Number.isFinite(p.voice_volume)&&p.voice_volume>=0&&p.voice_volume<=150){
      voiceVolume=p.voice_volume/100;
      try{localStorage.setItem(volumeKey,String(voiceVolume));}catch{}
      syncVolumeUI();
      if(playback?.gain)playback.gain.gain.value=voiceVolume;
    }
    if(typeof p.ui_volume==='number'&&Number.isFinite(p.ui_volume)&&p.ui_volume>=0&&p.ui_volume<=100){
      window.uiSfx?.setVolume?.(p.ui_volume,true);
    }
    if(el('live2dFps')&&typeof p.live2d_fps==='number'){
      el('live2dFps').value=String(p.live2d_fps);
    }
    if(el('live2dAA')&&typeof p.live2d_aa==='boolean'){
      el('live2dAA').value=p.live2d_aa?'on':'off';
    }
    window.bgmPlayer?.applyPrefs?.(p);
    return p;
  }catch{}
}
window.addEventListener('pagehide',()=>{
  stop();
  el('key').value='';
  sessionKeys.deepseek=sessionKeys.gemini='';
});
reset();
window.initialPetPrefs=hydratePrefsFromServer();
window.initialPetPrefs.finally(()=>pollVoiceStatus());
fetch('/chat/config').then(r=>r.json()).then(data=>{
  providerEnv=data.env||{deepseek:Boolean(data.configured),gemini:false};
  providerSavedState=data.saved_state||{deepseek:data.saved?.deepseek?'present':'absent',gemini:data.saved?.gemini?'present':'absent'};
  providerStorage=data.key_storage||providerStorage;
  providerMigration=data.key_migration||providerMigration;
  syncProviderUI();
  if(!hasStoredKey(currentProvider())&&!sessionKeys[currentProvider()])notice('首次使用请在设置中填写 API Key。');
}).catch(()=>notice('本机聊天服务未连接。'));
