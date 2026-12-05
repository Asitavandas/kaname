'use strict';
let inventory=null, planningBusy=false, inventoryEdit='', planningRequest=0;
let meraki=null, merakiBusy=false, merakiRequest=0;
const modeNames={manual:'Manual',read_only:'Read Only',managed:'Managed',import:'Import'};
function planningControls(){
  $('inventory-content').hidden=!can('network.devices');
  $('inventory-save').disabled=planningBusy||!inventory||!can('network.devices',true);
  $('inventory-list').querySelectorAll('button').forEach(x=>x.disabled=planningBusy||!can('network.devices',true));
  $('inventory-refresh').disabled=planningBusy;
  merakiControls();
}
function resetPlanning(){planningRequest++;inventory=null;planningBusy=false;inventoryEdit='';$('inventory-list').replaceChildren();$('inventory-count').textContent='';$('inventory-form').reset();$('inventory-query').value='';$('inventory-mode-filter').value='';$('inventory-editor').open=false;inventoryMode();resetMeraki();planningControls();}
function openPlanning(id){
  if(id==='network-devices'){
    run(loadInventory);
    run(loadMeraki);
  }else $('meraki-key').value='';
}
async function loadInventory(){
  if(!can('network.devices'))return;
  const request=++planningRequest;inventory=null;planningControls();
  const value=await api('/api/network/devices');if(request!==planningRequest)return;
  inventory=value;renderInventory();planningControls();
}
function actionButton(label,callback){const button=document.createElement('button');button.type='button';button.textContent=label;button.disabled=planningBusy;button.addEventListener('click',()=>run(callback));return button;}
function renderInventory(){
  const parent=$('inventory-list');parent.replaceChildren();const q=$('inventory-query').value.trim().toLocaleLowerCase('tr'),mode=$('inventory-mode-filter').value;
  const items=(inventory?.items||[]).filter(x=>(!mode||x.management_mode===mode)&&[x.name,x.vendor,x.model,x.ip,x.location].join(' ').toLocaleLowerCase('tr').includes(q));
  $('inventory-count').textContent=items.length+' / '+(inventory?.items.length||0)+' cihaz · Bağlantı etkin değil';
  for(const x of items){const row=document.createElement('article');row.className='inventory-row';const info=document.createElement('div'),title=document.createElement('strong'),detail=document.createElement('p'),status=document.createElement('small');title.textContent=x.name;detail.textContent=[x.vendor,x.model,x.ip||'IP belirtilmedi',x.location].filter(Boolean).join(' · ');status.textContent=modeNames[x.management_mode]+' · '+({direct:'Direct',cloud:'Cloud',none:'Bağlantı yok'}[x.connection_type])+' · Envanter kaydı';info.append(title,detail,status);row.append(info);
    if(can('network.devices',true)){const actions=document.createElement('div');actions.className='actions';actions.append(actionButton('Düzenle',async()=>editInventory(x)),actionButton('Sil',async()=>{if(confirm('“'+x.name+'” envanter kaydı silinsin mi?'))await planningMutation('/api/network/devices/delete',{id:x.id},inventory.revision,'inventory');}));row.append(actions);}parent.append(row);
  }if(!items.length){const p=document.createElement('p');p.textContent=inventory?.items.length?'Filtreye uygun cihaz yok.':'Henüz cihaz kaydı yok. Aşağıdan ilk cihazınızı ekleyin.';parent.append(p);}
}
function editInventory(x){inventoryEdit=x.id;$('inventory-form-title').textContent='Cihazı düzenle';for(const [id,key] of Object.entries({name:'name',type:'device_type',vendor:'vendor',model:'model',ip:'ip',location:'location',mode:'management_mode',connection:'connection_type',notes:'notes'}))$('inventory-'+id).value=x[key];inventoryMode();$('inventory-editor').open=true;$('inventory-name').focus();}
function inventoryMode(){const mode=$('inventory-mode').value,offline=['manual','import'].includes(mode);$('inventory-connection').disabled=offline;if(offline)$('inventory-connection').value='none';else if($('inventory-connection').value==='none')$('inventory-connection').value='direct';$('inventory-mode-help').textContent=offline?'Cihaz erişimi ve kimlik bilgisi gerekmez. Bu seçim envantere kaydedilir.':'Bağlantı tercihi envantere kaydedilir. Cihaz bağlantısı ayrı yönetilir.';}
function cancelInventory(){inventoryEdit='';$('inventory-form').reset();$('inventory-form-title').textContent='Yeni cihaz ekle';inventoryMode();}
async function planningMutation(path,payload,revision){if(planningBusy)return;planningBusy=true;planningControls();try{inventory=await api(path,{expected_revision:revision,...payload});renderInventory();cancelInventory();await refresh();run(loadMeraki);message('Envanter kaydedildi. Cihaz bağlantısı kurulmadı.');}catch(error){await loadInventory();throw error;}finally{planningBusy=false;planningControls();}}
$('inventory-form').addEventListener('submit',event=>{event.preventDefault();if(!inventory)return;const item={id:inventoryEdit};for(const [id,key]of Object.entries({name:'name',type:'device_type',vendor:'vendor',model:'model',ip:'ip',location:'location',mode:'management_mode',connection:'connection_type',notes:'notes'}))item[key]=$('inventory-'+id).value.trim();run(()=>planningMutation('/api/network/devices/save',{item},inventory.revision,'inventory'));});
$('inventory-mode').addEventListener('change',inventoryMode);$('inventory-cancel').addEventListener('click',cancelInventory);$('inventory-query').addEventListener('input',renderInventory);$('inventory-mode-filter').addEventListener('change',renderInventory);$('inventory-refresh').addEventListener('click',()=>run(()=>loadInventory()));

function merakiControls(){
  $('meraki-connection').hidden=!can('network.meraki');
  const disabled=merakiBusy||!meraki||!can('network.meraki',true)||location.protocol!=='https:';
  for(const id of ['meraki-organization','meraki-key','meraki-save'])$(id).disabled=disabled;
  for(const id of ['meraki-test','meraki-clear'])$(id).disabled=disabled||!meraki?.credential_saved;
}
function resetMeraki(){
  merakiRequest++;
  meraki=null;
  merakiBusy=false;
  $('meraki-form').reset();
  $('meraki-status').textContent='';
  $('meraki-feedback').textContent='';
  $('meraki-connection').open=false;
}
function renderMeraki(){
  $('meraki-organization').value=meraki?.organization_id||'';
  $('meraki-status').textContent=location.protocol!=='https:'?'Bağlantıyı yönetmek için paneli HTTPS ile açın.':
    meraki?.credential_saved?'API anahtarı kayıtlı.':'Henüz API anahtarı kayıtlı değil.';
  merakiControls();
}
async function loadMeraki(){
  if(!can('network.meraki')||merakiBusy)return;
  const request=++merakiRequest;
  meraki=null;
  merakiControls();
  const value=await api('/api/network/meraki');
  if(request!==merakiRequest)return;
  meraki=value;
  renderMeraki();
}
const merakiErrors={
  MERAKI_INVALID_RESOURCE:'Organizasyon kimliğini kontrol edin.',
  MERAKI_INVALID_CREDENTIAL:'API anahtarı biçimini kontrol edin.',
  MERAKI_UNAUTHORIZED:'Meraki API anahtarını kabul etmedi.',
  MERAKI_FORBIDDEN:'Bu anahtarın organizasyonun cihaz envanterini okuma yetkisi yok.',
  MERAKI_NOT_FOUND:'Meraki organizasyonu bulunamadı.',
  MERAKI_RATE_LIMITED:'Meraki istek sınırına ulaşıldı. Bir süre sonra tekrar deneyin.',
  MERAKI_PROBE_BUSY:'Bir bağlantı testi zaten çalışıyor.',
  MERAKI_TIMEOUT:'Meraki bağlantısı zaman aşımına uğradı.',
  MERAKI_UNAVAILABLE:'Meraki hizmetine erişilemedi.',
  MERAKI_TLS_VERIFICATION_FAILED:'Meraki HTTPS sertifikası doğrulanamadı.',
  MERAKI_HTTPS_REQUIRED:'Bu işlem için HTTPS kullanın.',
};
async function changeMeraki(action,extra={}){
  if(merakiBusy||!meraki||!can('network.meraki',true)||location.protocol!=='https:')return;
  const request=++merakiRequest;
  const expected=meraki.revision;
  merakiBusy=true;
  $('meraki-feedback').textContent=action==='test'?'Meraki bağlantısı sınanıyor…':'';
  merakiControls();
  try{
    const result=await api('/api/network/meraki/'+action,{expected_revision:expected,...extra});
    if(request!==merakiRequest)return;
    if(action!=='test'){
      meraki=result;
      renderMeraki();
      run(loadInventory);
    }
    $('meraki-feedback').textContent={save:'Bağlantı kaydedildi.',clear:'Bağlantı kaldırıldı.',test:'Meraki cihaz envanterine salt okunur bağlantı doğrulandı.'}[action];
  }catch(error){
    if(request!==merakiRequest)return;
    $('meraki-feedback').textContent=merakiErrors[error.code]||error.message;
    if(error.code==='REVISION_CONFLICT'){
      merakiBusy=false;
      await loadMeraki();
    }
  }finally{
    if(request===merakiRequest){merakiBusy=false;merakiControls();}
  }
}
$('meraki-form').addEventListener('submit',event=>{
  event.preventDefault();
  const connection={organization_id:$('meraki-organization').value.trim(),api_key:$('meraki-key').value.trim()};
  $('meraki-key').value='';
  run(()=>changeMeraki('save',{connection}));
});
$('meraki-test').addEventListener('click',()=>run(()=>changeMeraki('test')));
$('meraki-clear').addEventListener('click',()=>{
  if(confirm('Kayıtlı Meraki bağlantısı ve API anahtarı kaldırılsın mı?'))run(()=>changeMeraki('clear'));
});
inventoryMode();planningControls();
