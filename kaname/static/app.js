'use strict';
let session=null, csrf='', state=null, systemState=null, step=0, editingUser='', editingProfile='';
let authGeneration=0, booting=true, loginBusy=false, pollBusy=false, directoryBusy=false, systemLoading=false, systemRequest=0;
const catalogOffsets={users:0,groups:0,computers:0},catalogRequests={users:0,groups:0,computers:0};
let detailRequest=0,detailSelection=null,detailOffset=0,detailLoading=false;
let rejectedConflicts=[],directoryLoading=false,directoryRequest=0,networkLoading=false;
let networkState=null,directorySettings=null,editingVlan=null,editingRadius='',editingPolicy='',expandedPolicy='',networkRequest=0,policySaving=false;
let pkiBusy=false,pkiOffset=0,pkiRequest=0,pkiDrawer='',pkiTab='users',pkiFileGeneration=0,pkiRows=[];
let setupBase=null,setupBaseRevision=null,setupSaving=false,setupTouched=false,setupPlan=null,setupPlanKey='',setupAwaitingRead=false;
const viewNames={'windows-connector':'Windows yönetim bağlantısı','access-events':'Erişim kayıtları',services:'Servisler','network-devices':'Ağ cihazları',overview:'Kontrol merkezi',setup:'Temel ayarlar',policies:'Erişim kuralları',simulate:'Karar testi',audit:'İşlem geçmişi',certificates:'Sertifikalar',directory:'LDAP sunucuları',identities:'Kullanıcılar ve gruplar',system:'Panel yöneticileri',profiles:'Yetki profilleri',vlans:'Ağlar / VLAN','radius-clients':'RADIUS istemcileri',account:'Parolamı değiştir'};
const groupNames=new Map(), $=id=>document.getElementById(id);
const can=(key,write=false)=>session && (session.permissions[key]==='write'||(!write&&session.permissions[key]==='read'));
const viewPermissions={'access-events':['audit.events'],services:['system.services'],'network-devices':['network.devices'],setup:['setup.product','setup.directory','setup.network'],policies:['policies.rules'],simulate:['simulate.scenarios'],audit:['audit.events'],certificates:['certificates.authority'],directory:['directory.connection'],identities:['directory.catalog'],system:['system.administrators'],profiles:['system.profiles'],vlans:['network.vlans'],'radius-clients':['network.radius']};
viewPermissions['windows-connector']=['system.connectors'];
viewPermissions.overview=[...new Set(Object.values(viewPermissions).flat())];
let messageTimer=0;
function message(value,tone='info'){
  clearTimeout(messageTimer);const toast=$('message');toast.replaceChildren();toast.dataset.tone=tone;
  if(value){const text=document.createElement('span');text.textContent=value;const dismiss=document.createElement('button');dismiss.type='button';dismiss.className='message-dismiss';dismiss.setAttribute('aria-label','Bildirimi kapat');dismiss.textContent='×';dismiss.addEventListener('click',()=>message(''));toast.append(text,dismiss);if(tone!=='error')messageTimer=setTimeout(()=>toast.replaceChildren(),5000);}
  if(pkiDrawer)$('pki-feedback').textContent=value;if(!$('directory').hidden)$('ad-feedback').textContent=value;
}
function lock(){if(typeof resetConnector==='function')resetConnector();if(typeof resetDeployment==='function')resetDeployment();document.body.classList.add('auth-locked');if(typeof resetDashboard==='function')resetDashboard();resetAccountMenu();if(typeof resetAccessEvents==='function')resetAccessEvents();resetSetup();if(typeof resetAudit==='function')resetAudit();$('panel-loading').hidden=true;$('login-title').textContent='ΛuthWire giriş';$('login-description').textContent='Panel kullanıcı adı ve parolanızla giriş yapın.';if(typeof resetServices==='function')resetServices();message('');$('login-form').hidden=false;$('panel-recovery').hidden=true;if(typeof resetPlanning==='function')resetPlanning();if(typeof resetDevices==='function')resetDevices();if(typeof resetUserEnrollment==='function')resetUserEnrollment();setNavigation(false);setIdentityTab('users');closePKIDrawer();pkiRows=[];clearPKISecrets();$('pki-csr').value='';$('pki-username').value='';$('pki-certificates').replaceChildren();pkiRequest++;pkiOffset=0;authGeneration++;networkRequest++;directoryRequest++;directoryLoading=false;networkLoading=false;rejectedConflicts=[];networkState=null;directorySettings=null;editingPolicy='';expandedPolicy='';$('policy-query').value='';policySaving=false;closePolicyEditor();editingVlan=null;editingRadius='';$('radius-secret').value='';$('radius-secret').type='password';$('radius-instructions').textContent='';$('ad-alert').hidden=true;$('conflict-alert').hidden=true;for(const id of ['vlan-list','radius-list','policy-vlan','sim-group'])$(id).replaceChildren();for(const id of ['ad-name','ad-ou','vlan-id','vlan-name','vlan-description','radius-name','radius-ip'])$(id).value='';systemRequest++;catalogRequests.users++;catalogRequests.groups++;catalogRequests.computers++;detailRequest++;detailSelection=null;detailLoading=false;if($('directory-detail').open)$('directory-detail').close();directoryBusy=false;systemLoading=false;session=null;csrf='';state=null;systemState=null;groupNames.clear();policyLabels.clear();$('admin-user-form').hidden=true;$('admin-profile-form').hidden=true;$('profile-permissions').replaceChildren();$('admin-user-profile').replaceChildren();$('workspace').hidden=true;$('account-bar').hidden=true;$('login').hidden=false;$('sim-identity-type').value='computer';$('sim-identity-type').disabled=false;for(const id of ['sim-group-query','ad-password','admin-password','current-password','new-password','login-password','fqdn','domain','dc','clients','ad-host','ad-user','ad-domain','sim-group','admin-username','admin-profile-name','directory-users-query','directory-groups-query','directory-computers-query','detail-query'])$(id).value='';for(const id of ['review','result','directory-status','directory-users-count','directory-groups-count','directory-computers-count','detail-count','detail-title','detail-meta','detail-status','identities-status','account-name','ad-feedback','ad-credential-status'])$(id).textContent='';for(const id of ['directory-users-list','directory-groups-list','directory-computers-list','detail-list','policy-list','audit-list','admin-users-list','admin-profiles-list','pki-info'])$(id).replaceChildren();renderOverview();applyPermissions();}
function panelError(code,text,status=0){const error=new Error(text);error.code=code;error.status=status;return error;}
function readBackoff(ms,signal){
  return new Promise((resolve,reject)=>{
    let timer;
    const abort=()=>{clearTimeout(timer);signal.removeEventListener('abort',abort);reject(new DOMException('Read aborted','AbortError'));};
    if(signal.aborted){abort();return;}
    timer=setTimeout(()=>{signal.removeEventListener('abort',abort);resolve();},ms);
    signal.addEventListener('abort',abort,{once:true});
  });
}
function staleResponse(){return panelError('SESSION_CHANGED','Oturum değişti; önceki işlem yanıtı kullanılmadı.');}
async function api(path,data){
  const generation=authGeneration;
  const controller=new AbortController(), timeoutMs=data===undefined||path==='/api/auth/login'?15000:75000;
  const timer=setTimeout(()=>controller.abort(),timeoutMs);
  let response,value;
  try{
    for(let attempt=0;;attempt++){
    if(generation!==authGeneration)throw staleResponse();
    response=await fetch(path,{method:data===undefined?'GET':'POST',credentials:'same-origin',headers:{'Content-Type':'application/json',...(data!==undefined&&csrf?{'X-Kaname-CSRF':csrf}:{})},body:data===undefined?undefined:JSON.stringify(data),signal:controller.signal});
    value=await response.json();
    if(data!==undefined||response.status!==503||value.error!=='STORE_BUSY'||attempt>=2)break;
    await readBackoff(attempt===0?200:600,controller.signal);
    }
  }catch(error){
    if(generation!==authGeneration)throw staleResponse();
    if(error.code==='SESSION_CHANGED')throw error;
    if(error.name==='AbortError')throw panelError('REQUEST_TIMEOUT','Sunucu yanıtı zaman aşımına uğradı. İşlemin sonucunu kontrol edip yeniden deneyin.');
    throw panelError('CONNECTION_FAILED','Panel bağlantısı tamamlanamadı. Ağ bağlantısını ve tarayıcıdaki HTTPS uyarısını kontrol edin.');
  }finally{clearTimeout(timer);}
  if(generation!==authGeneration)throw staleResponse();
  const errors={POLICY_IDENTITY_SCOPE_INVALID:'Kullanıcı kapsamı bilgisayar zorunluluğuyla birlikte seçilemez. Doğrulama kapsamını kontrol edin.',POLICY_IDENTITY_SCOPE_MISMATCH:'Seçilen hesap doğrulama kapsamıyla uyumlu değil. Kullanıcı/bilgisayar seçimlerini kontrol edin.',STORE_BUSY:'Panel veritabanı şu anda başka bir işlemi tamamlıyor. Kısa bir süre sonra yeniden deneyin.',STORE_UNAVAILABLE:'Panel verilerine erişilemedi. Oturumunuz korunuyor; sorun sürerse sunucu kayıtlarını kontrol edin.',DEVICE_IP_EXISTS:'Bu yönetim IP adresi başka bir cihazda kayıtlı.',DEVICE_MODE_CONNECTION_INVALID:'Yönetim modu ve bağlantı tipi uyumlu değil.',PLANNING_ITEM_NOT_FOUND:'Kayıt silinmiş; listeyi yenileyin.',DRAFT_TARGET_REQUIRED:'Son AD listesinden en az bir kimlik seçin.',AD_SCOPE_NOT_FOUND:'Belirtilen OU veya DN bulunamadı. Kapsam genişletilmedi.',AD_SCOPE_AMBIGUOUS:'Bu adda birden fazla OU var. Tam DN girin.',AD_SCOPE_INVALID:'OU kapsamını kontrol edin. Her satırda bu domaine ait bir OU adı veya DN kullanın.',AD_CONNECT_FAILED:'LDAP sunucusunun 389 portuna erişilemedi.',AD_PASSWORD_REQUIRED:'Bu sunucu ve kullanıcı için bir parola girin.',CATALOG_OBJECT_NOT_FOUND:'Bu kayıt son AD kataloğunda yok. Kullanıcı/grup listesini yenileyin.',LOGIN_FAILED:'Kullanıcı adı veya parola doğru değil.',LOGIN_RATE_LIMIT:'Çok fazla giriş denemesi yapıldı. Bir dakika sonra tekrar deneyin.',UNAUTHORIZED:'Oturumunuz kapandı. Yeniden giriş yapın.',FORBIDDEN:'Bu işlem için profilinizde yetki yok.',CSRF_REQUIRED:'Oturum doğrulanamadı. Sayfayı yenileyin.',DELEGATION_DENIED:'Kendi yetkilerinizden daha yüksek yetki veremez veya bu hesabı değiştiremezsiniz.',PROFILE_IN_USE:'Bu profili kullanan hesapları önce başka bir profile taşıyın veya silin.',PROFILE_REQUIRED:'Kullanıcı için geçerli bir profil seçin.',ADMIN_NAME_EXISTS:'Bu kullanıcı veya profil adı zaten kullanılıyor.',AD_PLATFORM_UNSUPPORTED:'Bu işletim sistemi için AD okuyucusu desteklenmiyor.',AD_DNS_FAILED:'DC DNS adı çözümlenemedi.',AD_DC_IP_MISMATCH:'DC DNS adresi kayıtlı DC IP adresleriyle eşleşmiyor.',AD_BIND_FAILED:'AD bağlantısı kurulamadı. DNS, saat, Kerberos ve hesap bilgilerini kontrol edin.',AD_CREDENTIALS_REJECTED:'AD kullanıcı bilgilerini kabul etmedi. Otomatik denemeler durduruldu; bağlantı bilgilerini yeniden kaydedin.',AD_TIMEOUT:'AD yanıtı zaman aşımına uğradı.',AD_RETRY_LATER:'Tekrar denemeden önce 10 saniye bekleyin.',AD_QUERY_BUSY:'Bir AD okuması devam ediyor.',AD_DOMAIN_MISMATCH:'DC kayıtlı domaine ait değil.',AD_DIRECTORY_LIMIT:'AD okuma sınırı aşıldı. Önceki liste korundu.',AD_SEARCH_FAILED:'AD sorgusu veya nesne okuma tamamlanamadı.',AD_INVALID_RESPONSE:'AD okuyucusunun yanıtı doğrulanamadı.',AD_PROTOCOL_UNAVAILABLE:'Kerberos/LDAP okuyucusu başlatılamadı. Gerekli bileşenleri kontrol edin.',CONFIG_REQUIRED:'Önce Temel ayarlar ekranından domain ve DC IP adreslerini kaydedin.',REVISION_CONFLICT:'Başka bir kayıt yapıldı. Ekran yenilendi; tekrar deneyin.',INVALID_INPUT:'Alanları kontrol edin. Yeni panel parolası en az 8 karakter olmalıdır.'};
  if(!response.ok){if(response.status===401&&path!=='/api/auth/login')lock();if(value.error==='POLICY_CONFLICT'){rejectedConflicts=value.conflicts||[];showConflicts(rejectedConflicts);}const detail=value.diagnostic?' (aşama: '+value.diagnostic.stage+'; neden: '+value.diagnostic.reason+')':'';const failure=new Error((errors[value.error]||({POLICY_CONFLICT:'Politika çakışması var. Sağ alttaki açıklamayı kontrol edip çakışmayı düzeltin. Kural kaydedilmedi.',SECRET_STORE_UNAVAILABLE:'Korumalı kayıt açılamadı. Bağlantı parolasını yeniden kaydedin.',AD_SCOPE_INVALID:'OU/CN/DC konumunu kontrol edin; kayıtlı domain içinde bir konum kullanın.',AD_PASSWORD_REQUIRED:'Bağlantıyı ilk kez kaydederken veya hesabı değiştirirken parola girin.',VLAN_IN_USE:'Bu VLAN bir politikada kullanılıyor. Önce politikayı düzenleyin.',RADIUS_SECRET_INVALID:'Shared secret 16–128 yazdırılabilir karakter içermeli.',RADIUS_PORT_CONFLICT:'Authentication ve Accounting portları farklı olmalı.',VLAN_NOT_DEFINED:'Seçtiğiniz VLAN tanımlı değil. Önce Ağlar / VLAN ekranına ekleyin.',RADIUS_CLIENTS_MANAGED:'RADIUS cihazlarını RADIUS → RADIUS istemcileri ekranından düzenleyin.',RADIUS_SECRET_MISSING:'Bu cihaz için henüz shared secret kaydedilmedi.'}[value.error])||'İşlem tamamlanamadı: '+value.error)+detail);failure.code=value.error;failure.status=response.status;throw failure;}
  return value;
}
async function run(fn){try{await fn();}catch(error){if(error.code==='SESSION_CHANGED')return;message(error.message,'error');const conflictText=$('conflict-alert').hidden?'':$('conflict-alert').textContent;if(session&&error.code==='REVISION_CONFLICT'){try{await refresh();}catch(_) {}}if(error.code==='POLICY_CONFLICT'&&conflictText){$('conflict-alert').textContent=conflictText;$('conflict-alert').hidden=false;}}}
function configPatch(){
  const p={};if(can('setup.product',true))p.appliance_fqdn=$('fqdn').value.trim();
  if(can('setup.directory',true)){p.ad_domain=$('domain').value.trim();p.dc_ips=$('dc').value.split(',').map(x=>x.trim()).filter(Boolean);}
  if(can('setup.network',true)){
    p.access_modes=['wired','wireless'].filter(x=>$(x).checked);
    if(!setupBase)p.radius_clients=$('clients').value.split('\n').filter(x=>x.trim()).map(line=>{
      const parts=line.split(',');if(parts.length!==2||parts.some(x=>!x.trim()))throw new Error('Her RADIUS satırını ad,IP biçiminde yazın.');
      return {name:parts[0].trim(),ip:parts[1].trim(),access_type:'wired'};
    });
  }
  return Object.fromEntries(Object.entries(p).filter(([key,value])=>!setupBase||JSON.stringify(value)!==JSON.stringify(setupBase[key])));
}
function setupSteps(){return [0,1,2].filter(n=>can(['setup.product','setup.directory','setup.network'][n])).concat(viewPermissions.setup.some(k=>can(k))?[3]:[]);}
function setupHasEdits(){if(!setupTouched)return false;try{return Object.keys(configPatch()).length>0;}catch(_){return true;}}
function resetSetup(){setupBase=null;setupBaseRevision=null;setupSaving=false;setupTouched=false;setupPlan=null;setupPlanKey='';setupAwaitingRead=false;$('setup-ack').checked=false;$('setup-feedback').textContent='';$('setup-impact').hidden=true;$('setup-changes').replaceChildren();}
function setupValue(key,value){if(value===undefined||value===null)return 'Henüz kayıt yok';if(key==='radius_clients')return value.map(x=>x.name+' · '+x.ip+' · '+(x.access_type==='wireless'?'Kablosuz':'Kablolu')).join('\n')||'Kayıt yok';if(key==='access_modes')return value.map(x=>x==='wired'?'Kablolu':'Kablosuz').join(', ')||'Seçilmedi';return Array.isArray(value)?value.join(', '):String(value);}
function renderSetupReview(){
  setupPlan=null;const patchLabel={appliance_fqdn:'Sunucu DNS adı',ad_domain:'AD domaini',dc_ips:'Domain controller IP adresleri',access_modes:'Erişim türleri',radius_clients:'İlk RADIUS kayıtları'};
  const parent=$('setup-changes');parent.replaceChildren();$('setup-impact').hidden=true;
  if(!session||setupBaseRevision===null){$('review').textContent='Kayıtlı ayarlar yükleniyor.';return;}
  let patch;
  try{patch=configPatch();}catch(error){$('review').textContent='Değişiklik özeti hazırlanamadı.';$('setup-feedback').textContent=error.message;return;}
  const signature=JSON.stringify([setupBaseRevision,state?.revision,patch]);
  if(signature!==setupPlanKey){setupPlanKey=signature;$('setup-ack').checked=false;}
  const keys=Object.keys(patch),current=state?.config||{};
  $('review').textContent=JSON.stringify({...current,...patch},null,2);
  for(const key of keys){
    const row=document.createElement('tr');
    for(const text of [patchLabel[key],setupValue(key,setupBase?.[key]),setupValue(key,patch[key])]){const cell=document.createElement('td');cell.textContent=text;row.append(cell);}
    parent.append(row);
  }
  let invalid='';
  if(!setupBase&&!['appliance_fqdn','ad_domain','dc_ips','access_modes','radius_clients'].every(k=>k in patch))invalid='İlk kurulum için ürün, dizin ve ağ alanlarını birlikte kaydedebilen bir hesap gerekir.';
  if('appliance_fqdn'in patch&&!patch.appliance_fqdn||'ad_domain'in patch&&!patch.ad_domain)invalid='Sunucu DNS adı ve domain alanlarını doldurun.';
  if('dc_ips'in patch&&!patch.dc_ips.length)invalid='En az bir domain controller IP adresi girin.';
  if('access_modes'in patch&&!patch.access_modes.length)invalid='En az bir erişim türü seçin.';
  const stale=state?.revision!==setupBaseRevision,impact=!!setupBase&&keys.length>0;
  $('setup-impact').hidden=!impact;
  $('setup-feedback').textContent=setupAwaitingRead?'Kaydın sonucunu kontrol etmek için kayıtlı ayarları yeniden yükleyin.':
    stale?'Bu form açıldıktan sonra başka bir kayıt değişti. Yazdıklarınız korundu; kaydetmeden önce kayıtlı ayarları yeniden yükleyin.':
    invalid||(!keys.length?'Kayıtlı ayarlarda değişiklik yok.':'Yalnız aşağıdaki değişiklikler kaydedilecek.');
  if(!invalid&&!stale&&!setupAwaitingRead&&keys.length)setupPlan={expected_revision:setupBaseRevision,patch,impact};
}
function setupControls(){
  $('clients').readOnly=!!setupBase||!can('setup.network',true);
  $('setup-clients-hint').textContent=setupBase?'Bu liste yalnız görüntülenir. Cihazları ve shared secret değerlerini RADIUS → RADIUS istemcileri ekranından yönetin.':'Her satır: ad, kaynak IP. Shared secret ve kablosuz erişim türünü RADIUS istemcileri ekranından tamamlayın.';
  $('setup-reload').disabled=setupSaving;
  document.querySelectorAll('[data-step]').forEach(x=>x.disabled=setupSaving);
  $('back').disabled=setupSaving||setupSteps().indexOf(step)===0;$('next').disabled=setupSaving;
  if(setupSaving)for(const id of ['fqdn','domain','dc','wired','wireless','clients'])$(id).disabled=true;
  if(step===3)renderSetupReview();
  $('save').disabled=setupSaving||!setupPlan||setupPlan.impact&&!$('setup-ack').checked;
}
function showStep(number){const allowed=setupSteps();if(!allowed.length)return;step=allowed.includes(number)?number:allowed[0];document.querySelectorAll('[data-page]').forEach(x=>x.hidden=Number(x.dataset.page)!==step);document.querySelectorAll('[data-step]').forEach(x=>{x.hidden=!allowed.includes(Number(x.dataset.step));x.classList.toggle('active',Number(x.dataset.step)===step);});$('next').hidden=step===3;$('save').hidden=step!==3||!viewPermissions.setup.some(k=>can(k,true));setupControls();}
async function reloadSetup(){
  if(setupSaving)return;if(setupHasEdits()&&!confirm('Kaydedilmemiş form değişiklikleri bırakılsın ve güncel kayıtlar yüklensin mi?'))return;
  await refresh();fillConfig({force:true});message('Kayıtlı ayarlar yeniden yüklendi.');
}
async function saveSetup(){
  if(setupSaving||step!==3)return;renderSetupReview();
  if(!setupPlan||setupPlan.impact&&!$('setup-ack').checked)return;
  const payload=JSON.parse(JSON.stringify(setupPlan)),generation=authGeneration;delete payload.impact;
  setupSaving=true;setupControls();let committed=false;
  try{
    await api('/api/config',payload);committed=true;setupAwaitingRead=true;
    await refresh();fillConfig({force:true});message('Temel ayarlar kaydedildi. Sunucu ve ağ cihazı ayarları değiştirilmedi.');
  }catch(error){
    if(generation!==authGeneration||error.code==='SESSION_CHANGED')return;
    if(committed){message('Ayarlar kaydedildi, ancak güncel görünüm alınamadı. Kayıtlı ayarları yeniden yükleyin.','error');return;}
    if(['REQUEST_TIMEOUT','CONNECTION_FAILED'].includes(error.code))setupAwaitingRead=true;
    if(error.code==='INVALID_INPUT')error.message='Temel ayarları kontrol edin: DNS/domain adları, DC IP adresleri ve ilk RADIUS kayıtları geçerli olmalı.';
    throw error;
  }finally{if(generation===authGeneration){setupSaving=false;applyPermissions();}}
}
function closeNavigationGroups(){document.querySelectorAll('.nav-group').forEach(group=>{group.querySelector('.nav-heading').setAttribute('aria-expanded','false');group.querySelector('.nav-items').hidden=true;});}
function openNavigation(id){$('page-context').textContent=document.querySelector('[data-view="'+id+'"]')?.closest('[data-nav-section]')?.dataset.navSection||'ÇALIŞMA ALANI';closeNavigationGroups();if(window.matchMedia('(max-width:760px)').matches)setNavigation(false);syncOrbitNavigation();}
function setNavigation(open,{remember=false}={}){const mobile=window.matchMedia('(max-width:760px)').matches;document.body.classList.toggle('nav-open',open);document.body.classList.toggle('nav-collapsed',!open);$('nav-toggle').setAttribute('aria-expanded',String(open));$('nav-toggle').setAttribute('aria-label',open?'Ana menüyü gizle':'Ana menüyü aç');$('nav-scrim').hidden=!(mobile&&open);$('sidebar').inert=!open;$('sidebar').setAttribute('aria-hidden',String(!open));if(!open)closeNavigationGroups();if(remember&&!mobile)desktopNavigationOpen=open;}
function syncOrbitNavigation(){document.querySelectorAll('.nav-group').forEach(group=>group.querySelector('.nav-heading').classList.toggle('selected',!!group.querySelector('[data-view].selected')));}
function selectView(id){if(id!=='certificates')closePKIDrawer();$('page-title').textContent=viewNames[id]||'ΛuthWire';document.title='ΛuthWire • '+(viewNames[id]||'Yönetim');document.querySelectorAll('.view').forEach(x=>x.hidden=x.id!==id);document.querySelectorAll('[data-view]').forEach(x=>{x.classList.toggle('selected',x.dataset.view===id);if(x.dataset.view===id)x.setAttribute('aria-current','page');else x.removeAttribute('aria-current');});syncOrbitNavigation();}
function showView(id){selectView(id);if(typeof openConnector==='function')openConnector(id);if(typeof openDashboard==='function')openDashboard(id);if(typeof openAccessEvents==='function')openAccessEvents(id);if(typeof openAudit==='function')openAudit(id);if(typeof openServices==='function')openServices(id);if(typeof openPlanning==='function')openPlanning(id);openNavigation(id);if(id!=='directory')$('ad-password').value='';if(id!=='radius-clients'){$('radius-secret').value='';$('radius-secret').type='password';}if(id==='certificates'){setPKITab('bulk');run(async()=>{await loadCertificates();await loadDevices();});}if(id!=='certificates')clearPKISecrets();if(id==='directory')run(()=>loadDirectorySettings());if(id==='vlans'||id==='radius-clients')run(()=>loadNetwork());if(id==='policies'||id==='simulate')run(async()=>{if(id==='policies')await loadNetwork();await loadGroups(id==='simulate'?'sim':'policy');});if(id==='identities'){setIdentityTab('users');run(()=>loadDirectory());}if(id==='system'||id==='profiles')run(()=>loadSystem());}
function applyPermissions(){
  if (!can('network.devices') && typeof switchImportPanel !== 'undefined') switchImportPanel.reset();
  if(typeof connectorPermissions==='function')connectorPermissions();
  if(typeof dashboardPermissions==='function')dashboardPermissions();
  if(typeof accessPermissions==='function')accessPermissions();
  if(typeof auditPermissions==='function')auditPermissions();
  document.querySelectorAll('[data-view]').forEach(x=>x.hidden=!(viewPermissions[x.dataset.view]||[]).some(k=>can(k)));
  document.querySelectorAll('[data-open-view]').forEach(x=>x.hidden=!(viewPermissions[x.dataset.openView]||[]).some(k=>can(k)));
  document.querySelectorAll('.nav-group').forEach(group=>{group.hidden=![...group.querySelectorAll('[data-view]')].some(x=>!x.hidden);if(group.hidden){group.querySelector('.nav-heading').setAttribute('aria-expanded','false');group.querySelector('.nav-items').hidden=true;}});syncOrbitNavigation();
  document.querySelectorAll('[data-write]').forEach(x=>x.disabled=!can(x.dataset.write,true)||(x.dataset.write==='directory.connection'&&(directoryBusy||directoryLoading||!state?.directory_context?.configured))||(x.id==='directory-sync'&&(!(state?.directory_public?.reader_available??state?.directory_public?.windows_reader_available)||!directorySettings?.credentials_saved))||(x.dataset.write.startsWith('network.')&&x.dataset.write!=='network.devices'&&(networkLoading||!networkState))||(x.dataset.write==='policies.rules'&&policySaving)||(x.dataset.write.startsWith('system.')&&x.dataset.write!=='system.services'&&(!systemState||systemLoading)));
  for(const [resource,ids] of Object.entries({'setup.product':['fqdn'],'setup.directory':['domain','dc'],'setup.network':['clients','wired','wireless'],'directory.connection':['ad-host','ad-user','ad-password','ad-name','ad-ou','ad-sync-minutes','ad-check-minutes','ad-auto'],'network.vlans':['vlan-id','vlan-name','vlan-description'],'network.radius':['radius-name','radius-ip','radius-access-type','radius-secret','radius-auth-port','radius-account-port'],'policies.rules':['policy-name','policy-action','policy-vlan','policy-access','policy-enabled','policy-kind','policy-pick']}))for(const id of ids)$(id).disabled=!can(resource,true)||(resource==='policies.rules'&&policySaving)||(resource==='directory.connection'&&directoryLoading)||(resource.startsWith('network.')&&(networkLoading||!networkState));
  if(!can('policies.rules')&&$('policy-editor').open)closePolicyEditor();
  pkiControls();policyEditorControls();accountMenuControls();
  $('cancel-policy').disabled=policySaving||!can('policies.rules',true);
  applyPolicyControls();
  for(const [id,resource]of [['admin-users-list','system.administrators'],['admin-profiles-list','system.profiles']])$(id).querySelectorAll('button').forEach(button=>button.disabled=systemLoading||!can(resource,true));
  if(!can('directory.catalog')){for(const id of ['directory-users-list','directory-groups-list','directory-computers-list','detail-list'])$(id).replaceChildren();if($('directory-detail').open)$('directory-detail').close();}if(!can('system.administrators'))$('admin-users-list').replaceChildren();if(!can('system.profiles'))$('admin-profiles-list').replaceChildren();
  if(session){const current=document.querySelector('.view:not([hidden])')?.id;if(current!=='account'&&!(viewPermissions[current]||[]).some(k=>can(k))){const first=Object.keys(viewPermissions).find(k=>viewPermissions[k].some(p=>can(p)));selectView(first);openNavigation(first);}}
  if(typeof radiusOverviewPermissions==='function')radiusOverviewPermissions();showStep(step);if(typeof planningControls==='function')planningControls();
}
function fillConfig({force=false}={}){if(!force&&setupHasEdits())return;const c=state?.config||{};setupBase=state?.config?JSON.parse(JSON.stringify(state.config)):null;setupBaseRevision=state?.revision??null;setupTouched=false;setupPlanKey='';setupAwaitingRead=false;for(const [key,id] of [['appliance_fqdn','fqdn'],['ad_domain','domain']])$(id).value=c[key]||'';$('dc').value=(c.dc_ips||[]).join(', ');$('clients').value=(c.radius_clients||[]).map(x=>x.name+','+x.ip).join('\n');for(const mode of ['wired','wireless'])$(mode).checked=c.access_modes?c.access_modes.includes(mode):true;setupControls();}
function showConflicts(items){const box=$('conflict-alert');box.replaceChildren();box.hidden=!items?.length;if(!items?.length)return;const title=document.createElement('strong');title.textContent='Politika çakışması — düzeltme gerekli';box.append(title);for(const item of items){const p=document.createElement('p');p.textContent=item.policy_names.join(' / ')+' aynı bağlantı için farklı karar, VLAN veya koşul üretiyor.';box.append(p);}const note=document.createElement('p');note.textContent='Çakışmayı düzeltmeden kural kaydedilmez. Liste sırasını değiştirmek çözüm değildir.';box.append(note);}
function policyColumns(policy){
  const groups=policy.conditions.group_sids.map(sid=>groupNames.get(sid)||sid);
  const selector=policy.conditions.selector;
  const conditionLabel=selector?.type==='ou'?selector.dn:selector?.type==='everyone'?'Everyone ('+selector.domain+')':null;
  const access=(policy.conditions.access_types||[]).map(type=>({wired:'Kablolu',wireless:'Kablosuz'}[type]||type)).join(', ')||'Tüm erişim türleri';
  const vlan=networkState?.vlans?.find(item=>item.id===policy.vlan);
  return {groups:conditionLabel||(groups.length?groups.join(', '):'Kimlik koşulu yok'),access,vlan:policy.vlan===null?'—':'VLAN '+policy.vlan,vlanName:vlan?.name||'',decision:policy.action==='allow'?'İzin ver':'Reddet'};
}
function selectPolicyRow(id){
  if(policySaving||!can('policies.rules',true))return;
  expandedPolicy=expandedPolicy===id?'':id;
  for(const entry of $('policy-list').querySelectorAll('[data-policy-id]')){
    const open=entry.dataset.policyId===expandedPolicy;
    entry.classList.toggle('selected',open);
    entry.querySelector('.policy-summary').setAttribute('aria-expanded',String(open));
    entry.querySelector('.policy-action-row').hidden=!open;
  }
}
function renderPolicies(){
  const parent=$('policy-list');parent.replaceChildren();
  const policies=state?.policies||[],query=$('policy-query').value.trim().toLocaleLowerCase('tr-TR');
  const rows=policies.filter(p=>{const c=policyColumns(p);return [p.name,c.access,c.groups,c.vlan,c.vlanName,c.decision,p.enabled?'Etkin':'Devre dışı'].join(' ').toLocaleLowerCase('tr-TR').includes(query);});
  if(!rows.some(p=>p.id===expandedPolicy))expandedPolicy='';
  $('policy-count').textContent=query?rows.length+' / '+policies.length+' kural':policies.length+' kural';
  const head=document.createElement('thead'),heading=document.createElement('tr');
  for(const name of ['Kural Adı','Erişim Türü','Kullanıcı/Grup','VLAN','Karar','Durum']){const th=document.createElement('th');th.scope='col';th.textContent=name;heading.append(th);}
  head.append(heading);parent.append(head);
  if(!rows.length){const body=document.createElement('tbody'),row=document.createElement('tr'),cell=document.createElement('td');cell.colSpan=6;cell.className='policy-empty';cell.textContent=policies.length?'Aramanızla eşleşen kural bulunamadı.':'Henüz kural yok. Varsayılan karar: reddet.';row.append(cell);body.append(row);parent.append(body);}
  for(const p of rows){
    const entry=document.createElement('tbody');entry.dataset.policyId=p.id;entry.classList.toggle('selected',expandedPolicy===p.id);entry.classList.toggle('policy-disabled',!p.enabled);
    const row=document.createElement('tr');row.className='policy-row policy-summary';
    const c=policyColumns(p),name=document.createElement('td'),copy=document.createElement('div');copy.className='policy-name-wrap';
    const title=document.createElement('span');title.className='policy-name';title.textContent=p.name;
    const badge=document.createElement('span');badge.className='object-status '+(p.enabled?'enabled':'disabled');badge.textContent=p.enabled?'Etkin':'Devre dışı';
    copy.append(title);name.append(copy);row.append(name);
    for(const [i,text] of [c.access,c.groups].entries()){const cell=document.createElement('td');cell.textContent=text;if(i===1&&p.conditions.identity_types){const kind=document.createElement('small');kind.className='policy-identity-scope';kind.textContent=p.conditions.identity_types.map(x=>policyKindNames[x]).join(' + ')+' kimliği';cell.append(kind);}row.append(cell);}
    const vlan=document.createElement('td');vlan.append(document.createTextNode(c.vlan));if(c.vlanName){const small=document.createElement('small');small.textContent=c.vlanName;vlan.append(small);}row.append(vlan);
    const decision=document.createElement('td'),decisionBadge=document.createElement('span');decisionBadge.className='policy-decision '+(p.action==='allow'?'allow':'deny');decisionBadge.textContent=c.decision;decision.append(decisionBadge);row.append(decision);const status=document.createElement('td');status.append(badge);row.append(status);
    const menuRow=document.createElement('tr');menuRow.className='policy-action-row';menuRow.id='policy-actions-'+p.id;menuRow.hidden=expandedPolicy!==p.id;
    const menuCell=document.createElement('td');menuCell.colSpan=6;const actions=document.createElement('div');actions.className='actions';menuCell.append(actions);menuRow.append(menuCell);
    if(can('policies.rules',true)){
      row.tabIndex=0;row.setAttribute('aria-expanded',String(expandedPolicy===p.id));row.setAttribute('aria-controls',menuRow.id);
      row.addEventListener('click',()=>selectPolicyRow(p.id));
      row.addEventListener('keydown',event=>{if(event.key==='Enter'||event.key===' '){event.preventDefault();selectPolicyRow(p.id);}else if(event.key==='Escape'&&expandedPolicy===p.id){event.preventDefault();selectPolicyRow(p.id);}});
      const edit=document.createElement('button');edit.textContent='Düzenle';edit.addEventListener('click',()=>run(()=>openPolicyEditor(p)));
      const toggle=document.createElement('button');toggle.dataset.policyToggle=p.id;
      toggle.textContent=p.enabled?'Devre dışı bırak':'Etkinleştir';
      toggle.setAttribute('aria-label',p.name+' — '+toggle.textContent);
      toggle.title='Ayarları koruyarak politikayı '+(p.enabled?'devre dışı bırak':'etkinleştir');
      toggle.addEventListener('click',()=>run(()=>setPolicyEnabled(p.id,!p.enabled)));
      const remove=document.createElement('button');remove.textContent='Sil';remove.className='policy-delete';remove.dataset.policyDelete=p.id;remove.addEventListener('click',()=>confirmPolicyDelete(p));actions.append(edit,toggle,remove);
    }
    entry.append(row,menuRow);parent.append(entry);
  }
  showConflicts([...(state?.policy_conflicts||[]),...rejectedConflicts]);
  applyPolicyControls();
}
function applyPolicyControls(){
  document.querySelectorAll('#policy-list button').forEach(button=>button.disabled=policySaving||!can('policies.rules',true)||(button.hasAttribute('data-policy-toggle')&&$('policy-editor').open));
}
async function setPolicyEnabled(id,enabled){
  if(policySaving||!can('policies.rules',true)||$('policy-editor').open)return;
  if(!state.policies.some(p=>p.id===id&&p.enabled!==enabled))return;
  const policies=state.policies.map(p=>p.id===id?{...p,enabled}:p);
  await savePolicies(policies,enabled?'Politika etkinleştirildi. Yeni kimlik doğrulama denemelerinde değerlendirilir.':'Politika devre dışı bırakıldı. Ayarları korundu; yeni kimlik doğrulama denemelerinde değerlendirilmez.');
}

function renderPKI(){const info=state.pki_public,parent=$('pki-info');parent.replaceChildren();const ready=!!info?.initialized;$('pki-summary').textContent=!can('certificates.authority')?'Yetki yok':ready?'CA oluşturuldu':'Hazırlanacak';$('pki-status-label').textContent=ready?'CA hazır':'Henüz CA oluşturulmadı';$('pki-status-dot').classList.toggle('ready',ready);if(!ready){parent.textContent='Henüz CA oluşturulmadı.';return;}const list=document.createElement('dl');list.className='pki-information';const rows=[['Kurulum kimliği',info.instance_id],['CRL sürümü',String(info.crl_number)]];for(const [kind,label]of [['root','Root CA'],['issuer','İmzalayan CA']])rows.push([label+' SHA256',info[kind].fingerprint_sha256],[label+' son geçerlilik',info[kind].not_after]);for(const [label,value]of rows){const row=document.createElement('div'),term=document.createElement('dt'),description=document.createElement('dd');term.textContent=label;description.textContent=value;row.append(term,description);list.append(row);}parent.append(list);}
function renderDirectoryStatus(){if(!state)return;const d=state.directory_public;$('ad-domain').value=state.directory_context?.domain||state.config?.ad_domain||'';$('directory-summary').textContent=!(can('directory.catalog')||can('directory.connection'))?'Yetki yok':d?.catalog_available?'Dizin kaydı mevcut':'Bağlantı bekliyor';$('directory-sync').disabled=directoryBusy||directoryLoading||!directorySettings?.credentials_saved||!can('directory.connection',true)||!(d?.reader_available??d?.windows_reader_available)||!state.directory_context?.configured;$('directory-status').textContent=d?.catalog_available?'Son okuma: '+d.synced_at+' • '+d.counts.users+' kullanıcı • '+d.counts.groups+' grup • '+d.counts.computers+' bilgisayar':(d?.reader_available??d?.windows_reader_available)?'Bağlantı bilgilerini girerek dizini okuyabilirsiniz.':'AD okuyucusunun gerekli bileşenleri kurulu değil.';if(d?.dc_fqdn&&!$('ad-host').value&&can('directory.connection'))$('ad-host').value=d.dc_fqdn;const health=state.directory_health;$('ad-alert').hidden=!health||health.state!=='error';if(health?.state==='error')$('ad-alert').textContent=adHealthText(health.error)+' Son başarılı liste korundu. Bağlantı bilgilerini kontrol edin. Son kontrol: '+health.checked_at;$('identities-status').textContent=d?.catalog_available?'Son okuma: '+d.synced_at+(d.membership_available?' • Üyelik bilgileri mevcut':' • Üyelik bilgileri için Active Directory ekranından bir kez yeniden okuyun.'):'Önce Active Directory ekranından kullanıcı ve grupları getirin.';}
async function refresh({checkSession=true,includeAudit=true}={}){
  if(checkSession){const auth=await api('/api/auth/session');session=auth;csrf=auth.csrf;}
  state=await api('/api/state');
  $('panel-version').textContent='Ubuntu · '+state.version;
  if(setupBaseRevision!==null&&!setupSaving&&!setupHasEdits()&&!setupAwaitingRead)fillConfig({force:true});
  $('account-name').textContent=session.user.username;$('account-profile').textContent=session.user.profile_name;$('account-version').textContent='Yazılım sürümü '+state.version;
  $('revision').textContent='Kayıt sürümü '+state.revision;
  renderPolicies();renderPKI();renderDirectoryStatus();renderOverview();applyPermissions();
  if(includeAudit)await loadAudit();
}
async function loadAudit(){return loadAuditHistory({background:true});}
function panelRecovery(error){
  if(error.code==='SESSION_CHANGED')return;
  $('panel-loading').hidden=true;$('login-title').textContent='Panel bağlantısı';$('login-description').textContent='Bağlantı yeniden denenebilir.';
  document.body.classList.add('auth-locked');setNavigation(false);$('workspace').hidden=true;$('account-bar').hidden=true;$('login').hidden=false;
  $('login-form').hidden=true;$('panel-recovery').hidden=false;
  $('panel-recovery-message').textContent=session?'Girişiniz doğrulandı, ancak panel verileri yüklenemedi. Parolanızı yeniden girmeniz gerekmiyor.':'Panel bağlantısı tamamlanamadı. Yeniden deneyebilirsiniz.';
  message(error.message,'error');
}
async function openPanel(){
  await refresh({checkSession:false,includeAudit:false});
  fillConfig();$('panel-loading').hidden=true;$('panel-recovery').hidden=true;$('login-form').hidden=false;
  $('login').hidden=true;$('workspace').hidden=false;document.body.classList.remove('auth-locked');$('account-bar').hidden=false;
  showView(document.querySelector('.view:not([hidden])')?.id||'overview');
  restoreNavigation({fresh:true});
  // Optional lists cannot turn a valid login into a password prompt.
  run(()=>loadAudit());
  if(can('policies.rules'))run(()=>loadGroups());
}
async function restorePanel(){
  booting=true;$('login-form').hidden=true;$('panel-recovery').hidden=true;$('panel-loading').hidden=false;$('login-title').textContent='ΛuthWire';$('login-description').textContent='Oturumunuz kontrol ediliyor.';$('unlock').disabled=true;$('panel-retry').disabled=true;
  try{
    const auth=await api('/api/auth/session');
    authGeneration++;session=auth;csrf=auth.csrf;
    await openPanel();
  }catch(error){
    if(error.code==='UNAUTHORIZED'){lock();}
    else panelRecovery(error);
  }finally{booting=false;$('unlock').disabled=false;$('panel-retry').disabled=false;}
}
$('panel-retry').addEventListener('click',()=>{if(!booting&&!loginBusy)restorePanel();});
async function savePolicies(policies=state.policies,successMessage='Politikalar kaydedildi.',expectedRevision=state.revision){
  if(policySaving)return;
  const generation=authGeneration;policySaving=true;applyPermissions();
  try{
    await api('/api/policies',{expected_revision:expectedRevision,policies});
    rejectedConflicts=[];await refresh();message(successMessage);return true;
  }finally{if(generation===authGeneration){policySaving=false;applyPermissions();}}
}
async function loadGroups(kind='policy'){
  if(kind==='policy'){if(!can('policies.rules'))return;const generation=authGeneration,page=await api('/api/policies/labels');if(generation!==authGeneration||!can('policies.rules'))return;for(const object of page.items){policyLabels.set(object.sid,object);groupNames.set(object.sid,object.name);}renderPolicies();return;}
  if(!can('simulate.scenarios'))return;const generation=authGeneration,select=$('sim-group'),selected=[...select.selectedOptions].map(o=>o.value),page=await api('/api/policies/groups?q='+encodeURIComponent($('sim-group-query').value.trim()));if(generation!==authGeneration)return;select.replaceChildren();for(const object of page.items){const option=new Option(object.name+' ('+object.sam+')',object.sid);option.selected=selected.includes(object.sid);select.append(option);}
}

function directoryButton(object,kind){const button=document.createElement('button');button.className='directory-object';button.dataset.objectId=object.guid;const avatar=document.createElement('span');avatar.className='object-avatar';avatar.setAttribute('aria-hidden','true');avatar.textContent=kind==='computers'?'PC':kind==='users'?(object.name||object.sam||'?').slice(0,1).toLocaleUpperCase('tr'):'G';const copy=document.createElement('span');copy.className='object-copy';const name=document.createElement('span');name.className='object-name';name.textContent=object.name;const meta=document.createElement('small');meta.textContent=object.sam;copy.append(name,meta);const badge=document.createElement('span');badge.className='object-status '+(kind!=='groups'?(object.enabled?'enabled':'disabled'):'group');badge.textContent=kind!=='groups'?((kind==='computers'?'Bilgisayar · ':'')+(object.enabled?'Etkin':'Kapalı hesap')):(object.security_enabled===false?'Dağıtım grubu':'Güvenlik grubu');const arrow=document.createElement('span');arrow.className='object-arrow';arrow.setAttribute('aria-hidden','true');arrow.textContent='›';button.append(avatar,copy,badge,arrow);button.addEventListener('click',()=>run(()=>openDirectoryDetail(kind,object.guid)));return button;}
function pickGroup(object){if($('directory-detail').open)$('directory-detail').close();showView('policies');run(async()=>{await openPolicyEditor();policySelected.set(object.sid,{...object,kind:'group'});renderPolicySelected();message('Grup seçildi. Kuralı kontrol ederek TAMAM ile kaydedin.');});}
function catalogTable(kind,page){
 const table=document.createElement('table');table.className='identity-table';const caption=document.createElement('caption');caption.className='sr-only';caption.textContent={users:'Active Directory kullanıcıları',groups:'Active Directory grupları',computers:'Active Directory bilgisayarları'}[kind];table.append(caption);
 const head=document.createElement('thead'),heading=document.createElement('tr');for(const title of [kind==='groups'?'Grup adı':kind==='computers'?'Bilgisayar adı':'Ad soyad','Hesap adı',kind==='groups'?'Grup türü':'Hesap durumu','SID','İşlem']){const th=document.createElement('th');th.scope='col';th.textContent=title;heading.append(th);}head.append(heading);table.append(head);const body=document.createElement('tbody');
 for(const object of page.items){const row=document.createElement('tr');
  const first=document.createElement('td'),button=document.createElement('button');button.className='identity-name';button.dataset.objectId=object.guid;const dot=document.createElement('span');dot.className='identity-dot '+(kind==='groups'?'neutral':object.enabled?'enabled':'disabled');dot.setAttribute('aria-hidden','true');const name=document.createElement('strong');name.textContent=object.name;button.append(dot,name);button.addEventListener('click',()=>run(()=>openDirectoryDetail(kind,object.guid)));first.append(button);row.append(first);
  for(const [index,text]of [object.sam,kind==='groups'?(object.security_enabled===false?'Dağıtım grubu':'Güvenlik grubu'):(object.enabled?'Etkin':'Devre dışı'),object.sid].entries()){const td=document.createElement('td');td.textContent=text;td.className=['identity-account','identity-state','identity-sid'][index];row.append(td);}
  const action=document.createElement('td');if(kind==='groups'){groupNames.set(object.sid,object.name);if(object.security_enabled!==false&&can('policies.rules',true)){const b=document.createElement('button');b.textContent='Kuralda kullan';b.addEventListener('click',()=>pickGroup(object));action.append(b);}}
  if(!action.hasChildNodes()){const b=document.createElement('button');b.textContent='Üyelikleri gör';b.setAttribute('aria-label',object.name+' üyeliklerini gör');b.addEventListener('click',()=>run(()=>openDirectoryDetail(kind,object.guid)));action.append(b);}row.append(action);body.append(row);
 }
 if(!page.items.length){const row=document.createElement('tr'),cell=document.createElement('td');cell.colSpan=5;cell.className='identity-empty';cell.textContent=page.catalog_available?'Bu aramada sonuç yok.':'Henüz AD dizini okunmadı.';row.append(cell);body.append(row);}table.append(body);return table;
}
async function loadCatalogKind(kind){if(!can('directory.catalog'))return;const request=++catalogRequests[kind],generation=authGeneration,offset=catalogOffsets[kind],prefix='directory-'+kind;const page=await api('/api/directory/catalog?kind='+kind+'&offset='+offset+'&q='+encodeURIComponent($(prefix+'-query').value.trim()));if(request!==catalogRequests[kind]||generation!==authGeneration)return;const parent=$(prefix+'-list');parent.classList.add('identity-table-wrap');parent.replaceChildren(catalogTable(kind,page));$(prefix+'-count').textContent=page.total+' kayıt • '+(page.items.length?offset+1:0)+'–'+(offset+page.items.length);$(prefix+'-previous').disabled=offset===0;$(prefix+'-next').disabled=offset+page.items.length>=page.total;}
async function loadDirectory(){await Promise.all(['users','groups','computers'].map(kind=>loadCatalogKind(kind)));}
async function openDirectoryDetail(kind,id){detailSelection={kind,id};detailOffset=0;$('detail-query').value='';$('detail-list').replaceChildren();$('detail-title').textContent='Üyelik ayrıntıları';$('detail-meta').textContent='';$('detail-status').textContent='Yükleniyor…';$('detail-count').textContent='';if(!$('directory-detail').open)$('directory-detail').showModal();await loadDetail();}
async function loadDetail(){if(!detailSelection||!can('directory.catalog'))return;const request=++detailRequest,generation=authGeneration,{kind,id}=detailSelection;detailLoading=true;for(const name of ['detail-search','detail-previous','detail-next'])$(name).disabled=true;try{const value=await api('/api/directory/detail?kind='+kind+'&id='+id+'&offset='+detailOffset+'&q='+encodeURIComponent($('detail-query').value.trim()));if(request!==detailRequest)return;$('detail-title').textContent=value.object.name+' · '+(kind!=='groups'?'Üye olduğu gruplar':'Grup üyeleri');$('detail-meta').textContent=value.object.sam+' • Son okuma: '+value.synced_at+' • Tek domain';const notes=[];if(!value.membership_available)notes.push('Üyelik bilgileri bu eski katalogda bulunmuyor. Active Directory ekranından dizini yeniden okuyun.');else{notes.push(kind!=='groups'?'Üye olduğu gruplar':'Grup üyeleri');if(value.primary_group_unresolved)notes.push('Primary group katalogda bulunamadı.');if(value.unresolved_members)notes.push(value.unresolved_members+' katalog dışı üye referansı kapsam dışında.');if(value.computer_members)notes.push(value.computer_members+' bilgisayar üyesi.');if(value.nested_groups)notes.push(value.nested_groups+' iç içe grup değerlendirildi.');}$('detail-status').textContent=notes.join(' ');const parent=$('detail-list');parent.replaceChildren();for(const object of value.items){const row=document.createElement('div');row.className='policy-row';row.append(directoryButton(object,object.kind));const label=document.createElement('span');label.className='membership-label';label.textContent={direct:'Doğrudan',primary:'Primary group · Birincil grup',indirect:'İç içe grup üzerinden'}[object.membership];row.append(label);parent.append(row);}if(value.membership_available&&!value.items.length)parent.textContent=$('detail-query').value.trim()?'Bu aramada sonuç yok.':'Katalogda eşleşen üyelik yok.';$('detail-count').textContent=value.membership_available?value.total+' sonuç • '+(value.items.length?detailOffset+1:0)+'–'+(detailOffset+value.items.length):'Üyelik okuması bekleniyor';$('detail-previous').disabled=detailOffset===0;$('detail-next').disabled=detailOffset+value.items.length>=value.total;}catch(error){if(generation===authGeneration&&request===detailRequest)$('detail-status').textContent=error.message;throw error;}finally{if(generation===authGeneration&&request===detailRequest){detailLoading=false;$('detail-search').disabled=false;}}}
async function loadSystem(){if(!['system.administrators','system.profiles'].some(k=>can(k)))return;const generation=authGeneration,request=++systemRequest;systemLoading=true;applyPermissions();try{const value=await api('/api/system');if(request!==systemRequest)return;systemState=value;renderSystem();}finally{if(generation===authGeneration&&request===systemRequest){systemLoading=false;applyPermissions();}}}
function rowActions(parent,text,edit,remove,writable){const row=document.createElement('div');row.className='policy-row';const label=document.createElement('span');label.textContent=text;row.append(label);if(writable){const actions=document.createElement('div');actions.className='actions';for(const [name,fn]of [['Düzenle',edit],['Sil',remove]]){const b=document.createElement('button');b.textContent=name;b.addEventListener('click',()=>run(fn));actions.append(b);}row.append(actions);}parent.append(row);}
function renderSystem(){for(const id of ['admin-users-list','admin-profiles-list'])$(id).replaceChildren();for(const u of systemState.users||[])rowActions($('admin-users-list'),u.username+' • '+u.profile_name+' • '+(u.enabled?'Etkin':'Kapalı'),()=>editUser(u),async()=>{const own=u.id===session.user.id;const last=(systemState.users||[]).length===1;const question='“'+u.username+'” hesabı silinsin mi?'+(last?' Bu son hesaptır; silerseniz panelden yeniden giriş yapılamaz.':own?' Kendi hesabınızı siliyorsunuz; oturumunuz kapanacak.':'');if(confirm(question)){await api('/api/system/users/delete',{expected_revision:systemState.revision,id:u.id});if(own){lock();message('Hesap silindi.');}else{await loadSystem();message('Hesap silindi.');}}},can('system.administrators',true));for(const p of systemState.profiles||[])if(can('system.profiles'))rowActions($('admin-profiles-list'),p.name+' • '+p.mode+' • '+p.users_count+' hesap',()=>editProfile(p),async()=>{if(confirm('“'+p.name+'” profili silinsin mi?')){await api('/api/system/profiles/delete',{expected_revision:systemState.revision,id:p.id});await loadSystem();message('Profil silindi.');}},can('system.profiles',true));$('admin-user-profile').replaceChildren();for(const p of systemState.profiles||[]){const option=document.createElement('option');option.value=p.id;option.textContent=p.name;$('admin-user-profile').append(option);}applyPermissions();}
function editUser(u=null){if(!systemState||systemLoading)return;editingUser=u?.id||'';$('admin-user-form').hidden=false;$('user-form-title').textContent=u?'Kullanıcıyı düzenle':'Yeni kullanıcı';$('admin-username').value=u?.username||'';$('admin-password').value='';$('admin-user-profile').value=u?.profile_id||(systemState.profiles||[]).find(p=>p.name==='Admin_ReadOnly')?.id||systemState.profiles?.[0]?.id||'';$('admin-user-enabled').checked=u?Boolean(u.enabled):true;}
function editProfile(p=null){if(!systemState||systemLoading)return;editingProfile=p?.id||'';$('admin-profile-form').hidden=false;$('profile-form-title').textContent=p?'Profili düzenle':'Yeni profil';$('admin-profile-name').value=p?.name||'';$('admin-profile-mode').value=p?.mode||'Custom';renderPermissions(p?.grants||{});}
function renderPermissions(grants){const parent=$('profile-permissions');parent.replaceChildren();const table=document.createElement('table');table.className='permissions-table';const head=document.createElement('tr');for(const t of ['Menü','Sekme','Yetki']){const th=document.createElement('th');th.textContent=t;head.append(th);}table.append(head);for(const [key,labels]of Object.entries(systemState.resources)){const row=document.createElement('tr');for(const text of labels){const cell=document.createElement('td');cell.textContent=text;row.append(cell);}const cell=document.createElement('td'),select=document.createElement('select');select.dataset.resource=key;for(const [value,label]of [['none','Yetki yok'],['read','Read'],['write','Read / Write']]){const o=document.createElement('option');o.value=value;o.textContent=label;select.append(o);}select.value=grants[key]||'none';cell.append(select);row.append(cell);table.append(row);}parent.append(table);profileMode();}
function profileMode(){const mode=$('admin-profile-mode').value;document.querySelectorAll('[data-resource]').forEach(x=>{x.disabled=mode!=='Custom';if(mode!=='Custom')x.value=mode==='SuperAdmin'?'write':'read';});}
$('login-form').addEventListener('submit',event=>{
  event.preventDefault();if(booting||loginBusy)return;
  loginBusy=true;authGeneration++;
  run(async()=>{
    const button=$('unlock');button.disabled=true;
    try{
      const auth=await api('/api/auth/login',{username:$('login-user').value.trim(),password:$('login-password').value});
      authGeneration++;session=auth;csrf=auth.csrf;
      try{await openPanel();message('Panel açıldı.');}
      catch(error){if(error.code!=='UNAUTHORIZED')panelRecovery(error);throw error;}
    }finally{$('login-password').value='';loginBusy=false;button.disabled=false;}
  });
});
let accountPowerState=null,accountPowerLoading=false,accountPowerSending=false,accountPowerRequest=0,accountPowerTimer=null,accountPowerPending=null,policyDeletePending=null;
function closeAccountSystem(){ $('account-system-menu').hidden=true;$('account-system').setAttribute('aria-expanded','false'); }
function closeAccountMenu(focus=false){closeAccountSystem();$('account-menu').hidden=true;$('account-toggle').setAttribute('aria-expanded','false');if(focus&&!$('account-bar').hidden)$('account-toggle').focus();}
function resetAccountMenu(){
  accountPowerRequest++;clearTimeout(accountPowerTimer);accountPowerState=null;accountPowerLoading=false;accountPowerSending=false;accountPowerPending=null;policyDeletePending=null;
  closeAccountMenu();for(const id of ['power-confirm','delete-policy-confirm'])if($(id).open)$(id).close('cancel');
  $('account-power-status').textContent='';$('account-version').textContent='';$('account-profile').textContent='';$('delete-policy-description').textContent='';
}
function accountMenuControls(){
  $('account-system-row').hidden=!can('system.power');
  for(const id of ['account-reboot','account-poweroff'])$(id).disabled=!can('system.power',true)||accountPowerLoading||accountPowerSending||!accountPowerState?.available||accountPowerState?.busy===true;
  $('delete-policy-submit').disabled=policySaving||!can('policies.rules',true);
  $('power-confirm-submit').disabled=accountPowerSending||!can('system.power',true);
  if(!can('system.power')){closeAccountSystem();if($('power-confirm').open)$('power-confirm').close('cancel');}
}
async function loadAccountPower(){
  if(accountPowerLoading||!session||!can('system.power'))return;
  const generation=authGeneration,request=++accountPowerRequest;accountPowerLoading=true;accountMenuControls();$('account-power-status').textContent='Durum okunuyor…';
  try{
    const value=await api('/api/system/power');if(generation!==authGeneration||request!==accountPowerRequest)return;
    accountPowerState=value;const op=accountPowerPending&&value.operations?.find(x=>x.id===accountPowerPending);
    if(op&&['failed','interrupted'].includes(op.state)){accountPowerSending=false;accountPowerPending=null;message('Sistem talebi tamamlanamadı. Güncel durumu kontrol edin.','error');}
    $('account-power-status').textContent=!can('system.power',true)?'Salt okunur yetki':value.busy?'Bir sistem veya servis işlemi bekliyor.':'';
    if(accountPowerPending&&op&&['queued','running'].includes(op.state))accountPowerTimer=setTimeout(loadAccountPower,1500);
  }catch(error){if(generation!==authGeneration||request!==accountPowerRequest)return;accountPowerState=null;$('account-power-status').textContent='Sunucu yönetimine erişilemiyor.';}
  finally{if(generation===authGeneration&&request===accountPowerRequest){accountPowerLoading=false;accountMenuControls();}}
}
function openAccountSystem(){
  if(!session||!can('system.power')||$('account-menu').hidden)return;
  $('account-system-menu').hidden=false;$('account-system').setAttribute('aria-expanded','true');loadAccountPower();
}
function openAccountMenu(keyboard=false){
  if(!session)return;$('account-menu').hidden=false;$('account-toggle').setAttribute('aria-expanded','true');accountMenuControls();
  if(keyboard)accountItems().find(x=>!x.disabled)?.focus();
}
function accountItems(){return [...$('account-menu').querySelectorAll(':scope>button,#account-system')].filter(x=>!x.closest('[hidden]'));}
$('account-toggle').addEventListener('click',()=>{$('account-menu').hidden?openAccountMenu():closeAccountMenu();});
$('account-toggle').addEventListener('keydown',e=>{if(['ArrowDown','ArrowUp'].includes(e.key)){e.preventDefault();openAccountMenu(true);}});
$('account-system').addEventListener('mouseenter',openAccountSystem);$('account-system').addEventListener('click',openAccountSystem);
$('account-system-row').addEventListener('mouseleave',()=>{if(!$('account-system-row').contains(document.activeElement))closeAccountSystem();});
$('account-menu').addEventListener('keydown',event=>{
  const inSub=$('account-system-menu').contains(event.target);
  if(event.key==='Escape'){event.preventDefault();event.stopPropagation();if(inSub){closeAccountSystem();$('account-system').focus();}else closeAccountMenu(true);return;}
  if(event.target===$('account-system')&&['ArrowLeft','ArrowRight'].includes(event.key)){event.preventDefault();openAccountSystem();$('account-reboot').focus();return;}
  if(inSub&&event.key==='ArrowRight'){event.preventDefault();closeAccountSystem();$('account-system').focus();return;}
  if(!['ArrowDown','ArrowUp','Home','End'].includes(event.key))return;
  event.preventDefault();const items=(inSub?[...$('account-system-menu').querySelectorAll('button')]:accountItems()).filter(x=>!x.disabled),index=items.indexOf(document.activeElement);
  const next=event.key==='Home'?0:event.key==='End'?items.length-1:(index+(event.key==='ArrowDown'?1:items.length-1))%items.length;items[next]?.focus();
});
document.addEventListener('pointerdown',event=>{if(!$('account-bar').contains(event.target))closeAccountMenu();});
document.addEventListener('focusin',event=>{if(!$('account-bar').contains(event.target))closeAccountMenu();});
document.addEventListener('keydown',event=>{if(event.key==='Escape'&&!event.defaultPrevented&&!$('account-menu').hidden){event.preventDefault();closeAccountMenu(true);}});
function confirmPolicyDelete(policy){
  if(policySaving||!can('policies.rules',true))return;
  policyDeletePending={id:policy.id,revision:state.revision,policies:structuredClone(state.policies)};
  $('delete-policy-description').textContent='“'+policy.name+'” kuralı silinsin mi? Bu kural sonraki kimlik doğrulama denemelerinde değerlendirilmez.';
  $('delete-policy-confirm').showModal();
}
$('delete-policy-confirm').addEventListener('close',()=>{
  const pending=policyDeletePending;policyDeletePending=null;if($('delete-policy-confirm').returnValue!=='confirm'||!pending||!can('policies.rules',true)||policySaving)return;
  run(()=>savePolicies(pending.policies.filter(p=>p.id!==pending.id),'Kural silindi.',pending.revision));
});
function confirmAccountPower(action){
  if(!can('system.power',true)||accountPowerSending||!accountPowerState?.available||accountPowerState?.busy)return;
  const reboot=action==='reboot';closeAccountMenu();$('power-confirm').dataset.action=action;
  $('power-confirm-title').textContent=reboot?'Sunucuyu yeniden başlat':'Sunucuyu kapat';
  $('power-confirm-impact').textContent=reboot?'AuthWire’ın çalıştığı Linux sunucusu yeniden başlatılacak. Panel ve yeni 802.1X kimlik doğrulamaları sunucu açılana kadar kullanılamayacak.':'AuthWire’ın çalıştığı Linux sunucusu kapatılacak. Panel ve yeni 802.1X kimlik doğrulamaları duracak. Tekrar açmak için sanallaştırma yönetimine veya fiziksel erişime ihtiyaç duyacaksınız.';
  $('power-confirm-feedback').textContent='Ayarlar ve kayıtlı veriler korunarak normal işletim sistemi işlemi uygulanır.';
  $('power-confirm').showModal();
}
$('account-reboot').addEventListener('click',()=>confirmAccountPower('reboot'));$('account-poweroff').addEventListener('click',()=>confirmAccountPower('poweroff'));
$('power-confirm').addEventListener('close',()=>{
  if($('power-confirm').returnValue!=='confirm'||accountPowerSending||!can('system.power',true))return;
  const action=$('power-confirm').dataset.action,generation=authGeneration;accountPowerSending=true;accountPowerPending=crypto.randomUUID();accountMenuControls();
  run(async()=>{
    try{await api('/api/system/power/action',{action,confirmed:true,request_id:accountPowerPending});if(generation!==authGeneration)return;message(action==='reboot'?'Yeniden başlatma talebi alındı. Panel bağlantısı kesilecek; sunucu açıldığında sayfayı yenileyin.':'Kapatma talebi alındı. Panel bağlantısı kesilecek.');accountPowerTimer=setTimeout(loadAccountPower,1000);}
    catch(error){if(generation!==authGeneration)return;accountPowerSending=false;message(error.message+' Talep otomatik tekrarlanmadı; güncel durumu kontrol edin.','error');await loadAccountPower();}
    finally{if(generation===authGeneration)accountMenuControls();}
  });
});

$('logout').addEventListener('click',()=>run(async()=>{closeAccountMenu();await api('/api/auth/logout',{});lock();message('Çıkış yapıldı.');}));
$('my-password').addEventListener('click',()=>{closeAccountMenu();showView('account');});
$('password-form').addEventListener('submit',event=>{event.preventDefault();run(async()=>{try{await api('/api/auth/password',{current:$('current-password').value,new:$('new-password').value});lock();message('Parola değişti. Yeni parolanızla giriş yapın.');}finally{$('current-password').value='';$('new-password').value='';}});});
document.querySelectorAll('[data-view]').forEach(b=>b.addEventListener('click',()=>{showView(b.dataset.view);}));
document.querySelectorAll('[data-step]').forEach(b=>b.addEventListener('click',()=>run(()=>showStep(Number(b.dataset.step)))));
$('back').addEventListener('click',()=>run(()=>{const a=setupSteps();showStep(a[Math.max(0,a.indexOf(step)-1)]);}));$('next').addEventListener('click',()=>run(()=>{const a=setupSteps();showStep(a[Math.min(a.length-1,a.indexOf(step)+1)]);}));
$('save').addEventListener('click',()=>run(saveSetup));
$('setup-reload').addEventListener('click',()=>run(reloadSetup));
$('setup-ack').addEventListener('change',setupControls);
for(const id of ['fqdn','domain','dc','clients','wired','wireless'])$(id).addEventListener('input',()=>{setupTouched=true;setupControls();});
$('refresh-pki').addEventListener('click',()=>run(async()=>{await refresh();await loadCertificates();}));
$('policy-query').addEventListener('input',renderPolicies);
$('new-policy').addEventListener('click',()=>run(()=>openPolicyEditor()));
const policyLabels=new Map(),policySelected=new Map();
let policyPickerSelection=new Map(),policyTargetOffset=0,policyTargetRequest=0,policyEditorRequest=0,policyTargetBusy=false,policyTargetTotal=0;
let policyScopeTouched=false,policyOriginalScope='computer';
const policyKindNames={computer:'Bilgisayar',user:'Kullanıcı',group:'Grup'};
function policyEditorControls(){
  const blocked=policySaving||!can('policies.rules',true);
  for(const id of ['policy-name','policy-access','policy-kind','policy-selector','policy-ou-dn','policy-identity-scope','policy-pick','policy-enabled','add-policy','cancel-policy'])$(id).disabled=blocked;
  const selector=$('policy-selector').value,principals=selector==='principals';
  $('policy-kind').disabled=blocked||!principals;$('policy-pick').disabled=blocked||!principals;
  $('policy-selected').hidden=!principals;
  $('policy-selection-help').hidden=!principals;
  $('policy-ou-label').hidden=selector!=='ou';$('policy-ou-fields').hidden=selector!=='ou';
  $('policy-ou-dn').required=selector==='ou';
  $('policy-vlan').disabled=blocked||$('policy-action').value==='deny';
  $('policy-selected').querySelectorAll('button').forEach(b=>b.disabled=blocked||!principals);
  for(const id of ['policy-target-query','policy-target-search','policy-picker-done','policy-picker-cancel'])$(id).disabled=blocked;
  $('policy-target-previous').disabled=blocked||policyTargetBusy||policyTargetOffset===0;
  $('policy-target-next').disabled=blocked||policyTargetBusy||policyTargetOffset+100>=policyTargetTotal;
}
function closePolicyPicker(commit=false){
  policyTargetRequest++;policyTargetBusy=false;
  if(commit){policySelected.clear();for(const [sid,item]of policyPickerSelection)policySelected.set(sid,item);renderPolicySelected();}
  policyPickerSelection.clear();$('policy-picker').hidden=true;$('policy-modal-main').inert=false;$('policy-target-results').replaceChildren();
  if($('policy-editor').open)$('policy-kind').focus();
}
function closePolicyEditor(){
  policyEditorRequest++;closePolicyPicker();if($('policy-editor').open)$('policy-editor').close();
  policySelected.clear();editingPolicy='';$('policy-form').reset();$('policy-form-error').textContent='';$('policy-selected').replaceChildren();applyPolicyControls();
}
function autoPolicyIdentityScope(){
  if(editingPolicy||policyScopeTouched)return;
  const kinds=new Set([...policySelected.values()].filter(x=>['user','computer'].includes(x.kind)).map(x=>x.kind));
  if(kinds.size)$('policy-identity-scope').value=kinds.size===2?'both':[...kinds][0];
  else if(!policySelected.size)$('policy-identity-scope').value='computer';
}
$('policy-identity-scope').addEventListener('change',()=>{policyScopeTouched=true;});
$('policy-selector').addEventListener('change',policyEditorControls);
function renderPolicySelected(){
  autoPolicyIdentityScope();
  const parent=$('policy-selected');parent.replaceChildren();
  for(const [sid,item]of policySelected){const button=document.createElement('button');button.type='button';button.className='rule-chip';button.textContent=(policyKindNames[item.kind]?policyKindNames[item.kind]+' · ':'')+(item.name||sid)+' ×';button.title=sid;button.setAttribute('aria-label',(item.name||sid)+' seçimini kaldır');button.addEventListener('click',()=>{policySelected.delete(sid);renderPolicySelected();});parent.append(button);}
  policyEditorControls();
}
async function openPolicyEditor(policy=null){
  if(policySaving||!can('policies.rules',true))return;
  closePolicyEditor();const request=++policyEditorRequest,generation=authGeneration;
  await loadNetwork();await loadGroups();if(request!==policyEditorRequest||generation!==authGeneration||!can('policies.rules',true))return;
  editingPolicy=policy?.id||'';$('policy-form-title').textContent=policy?'Kuralı düzenle':'Yeni kural';
  $('policy-name').value=policy?.name||'';$('policy-access').value=!policy?'both':policy.conditions.access_types.length===2?'both':policy.conditions.access_types[0]||'any';
  const explicit=policy?.conditions.identity_types;
  policyScopeTouched=false;policyOriginalScope=!policy?'computer':!explicit?'legacy':explicit.length===2?'both':explicit[0];
  const legacy=$('policy-identity-scope').querySelector('[value="legacy"]');legacy.hidden=!policy;legacy.disabled=!policy;
  $('policy-identity-scope').value=policyOriginalScope;
  $('policy-selector').value=policy?.conditions.selector?.type||'principals';
  $('policy-ou-dn').value=policy?.conditions.selector?.dn||'';
  $('policy-action').value=policy?.action||'allow';$('policy-vlan').value=String(policy?.vlan||'');$('policy-enabled').value=String(policy?.enabled??true);
  for(const sid of policy?.conditions.group_sids||[])policySelected.set(sid,policyLabels.get(sid)||{sid,name:groupNames.get(sid)||sid,kind:''});
  renderPolicySelected();$('policy-editor').showModal();applyPermissions();$('policy-name').focus();
}
async function loadPolicyTargets(){
  if($('policy-picker').hidden||!can('policies.rules',true))return;
  const request=++policyTargetRequest,generation=authGeneration,kind=$('policy-kind').value;
  policyTargetBusy=true;$('policy-target-results').replaceChildren();$('policy-target-count').textContent='Kimlikler yükleniyor…';policyEditorControls();
  try{
    const page=await api('/api/policies/targets?kind='+kind+'&offset='+policyTargetOffset+'&q='+encodeURIComponent($('policy-target-query').value.trim()));
    if(request!==policyTargetRequest||generation!==authGeneration||$('policy-picker').hidden)return;
    policyTargetTotal=page.total;
    for(const object of page.items){const item={...object,kind},label=document.createElement('label'),check=document.createElement('input'),copy=document.createElement('span'),name=document.createElement('strong'),meta=document.createElement('small');
      check.type='checkbox';check.value=item.sid;check.checked=policyPickerSelection.has(item.sid);name.textContent=item.name;meta.textContent=item.sam;copy.append(name,meta);
      check.addEventListener('change',()=>{if(check.checked)policyPickerSelection.set(item.sid,item);else policyPickerSelection.delete(item.sid);$('policy-picker-count').textContent=policyPickerSelection.size+' kimlik seçildi';});label.append(check,copy);$('policy-target-results').append(label);
    }
    $('policy-target-count').textContent=!page.catalog_available?'AD kataloğu yok. Önce Active Directory senkronizasyonunu tamamlayın.':page.total?(policyTargetOffset+1)+'–'+Math.min(policyTargetOffset+page.items.length,page.total)+' / '+page.total:'Eşleşen kimlik yok.';
  }catch(error){if(request===policyTargetRequest){$('policy-target-count').textContent=error.message;policyTargetTotal=0;}}
  finally{if(request===policyTargetRequest){policyTargetBusy=false;policyEditorControls();}}
}
function openPolicyPicker(){
  if(!can('policies.rules',true)||policySaving||!$('policy-editor').open||$('policy-selector').value!=='principals')return;
  if(!$('policy-kind').value)$('policy-kind').value='group';
  policyPickerSelection=new Map(policySelected);policyTargetOffset=0;policyTargetTotal=0;$('policy-target-query').value='';
  $('policy-picker-title').textContent=policyKindNames[$('policy-kind').value]+' seçimi';$('policy-picker-count').textContent=policyPickerSelection.size+' kimlik seçildi';
  $('policy-modal-main').inert=true;$('policy-picker').hidden=false;$('policy-target-query').focus();loadPolicyTargets();
}
$('policy-kind').addEventListener('change',()=>{if($('policy-kind').value)openPolicyPicker();});
$('policy-pick').addEventListener('click',openPolicyPicker);
$('policy-picker-done').addEventListener('click',()=>closePolicyPicker(true));
$('policy-picker-cancel').addEventListener('click',()=>closePolicyPicker(false));
$('policy-target-search').addEventListener('click',()=>{policyTargetOffset=0;loadPolicyTargets();});
$('policy-target-query').addEventListener('keydown',e=>{if(e.key==='Enter'){e.preventDefault();$('policy-target-search').click();}});
$('policy-target-previous').addEventListener('click',()=>{policyTargetOffset=Math.max(0,policyTargetOffset-100);loadPolicyTargets();});
$('policy-target-next').addEventListener('click',()=>{policyTargetOffset+=100;loadPolicyTargets();});
$('policy-editor').addEventListener('keydown',e=>{
  if($('policy-picker').hidden||e.key!=='Tab')return;
  const elements=[...$('policy-picker').querySelectorAll('input,button')].filter(x=>!x.disabled),first=elements[0],last=elements.at(-1);
  if(e.shiftKey&&document.activeElement===first){e.preventDefault();last.focus();}else if(!e.shiftKey&&document.activeElement===last){e.preventDefault();first.focus();}
});
$('policy-editor').addEventListener('cancel',e=>{e.preventDefault();if(policySaving)return;if(!$('policy-picker').hidden)closePolicyPicker();else closePolicyEditor();});
$('cancel-policy').addEventListener('click',()=>{if(!policySaving)closePolicyEditor();});
$('policy-action').addEventListener('change',policyEditorControls);
$('policy-form').addEventListener('submit',async event=>{
  event.preventDefault();if(policySaving||!can('policies.rules',true))return;
  const generation=authGeneration,request=policyEditorRequest;
  $('policy-form-error').textContent='';
  try{
    const action=$('policy-action').value,old=state.policies.find(p=>p.id===editingPolicy),access=$('policy-access').value;
    if(action==='allow'&&!$('policy-vlan').value)throw new Error('VLAN seçin. VLAN tanımlı değilse önce Ağ → VLAN ekranından ekleyin.');
    const selectorKind=$('policy-selector').value;
    const selected=selectorKind==='principals'?[...policySelected.values()]:[];
    if(selected.length>100)throw new Error('Bir kuralda en fazla 100 kimlik seçebilirsiniz.');
    const scope=$('policy-identity-scope').value;
    if(scope==='legacy'&&!old)throw new Error('Doğrulama kapsamını seçin.');
    const types=scope==='legacy'?null:scope==='both'?['user','computer']:[scope];
    if(types&&selected.some(x=>['user','computer'].includes(x.kind)&&!types.includes(x.kind)))throw new Error('Seçilen hesap doğrulama kapsamıyla uyumlu değil. Kapsamı veya hesap seçimini değiştirin.');
    if(scope==='legacy'&&old.constraints.require_domain_device&&selected.some(x=>x.kind==='user'))throw new Error('Bu kural bilgisayar doğrulaması istiyor. Kullanıcı eklemek için doğrulama kapsamını açıkça seçin.');
    const constraints=old&&scope===policyOriginalScope?{...old.constraints}:{eap_methods:old?.constraints.eap_methods||['EAP-TLS'],require_domain_device:scope==='computer'};
    const conditions={group_sids:selected.map(item=>item.sid),access_types:access==='both'?['wired','wireless']:access==='any'?[]:[access],nas_ips:old?.conditions.nas_ips||[]};
    if(selectorKind!=='principals'){
      conditions.selector={type:selectorKind,domain:state.config.ad_domain};
      if(selectorKind==='ou')conditions.selector.dn=$('policy-ou-dn').value.trim();
      constraints.eap_methods=['EAP-TLS'];
    }
    if(types)conditions.identity_types=old?.conditions.identity_types&&scope===policyOriginalScope?[...old.conditions.identity_types]:types;
    const policy={id:editingPolicy||crypto.randomUUID(),name:$('policy-name').value.trim(),enabled:$('policy-enabled').value==='true',conditions,constraints,action,vlan:action==='allow'?Number($('policy-vlan').value):null};
    if(await savePolicies([...state.policies.filter(p=>p.id!==policy.id),policy])){
      for(const item of selected){policyLabels.set(item.sid,item);groupNames.set(item.sid,item.name);}
      if(generation===authGeneration&&request===policyEditorRequest){closePolicyEditor();renderPolicies();}
    }
  }catch(error){if(generation===authGeneration&&request===policyEditorRequest){$('policy-form-error').textContent=error.message;message(error.message,'error');if(error.code==='REVISION_CONFLICT')await refresh();}}
});

$('scenario').addEventListener('change',()=>{const outside=$('scenario').value==='outside';if(outside)$('sim-identity-type').value='computer';$('sim-identity-type').disabled=outside;});
$('run-simulation').addEventListener('click',()=>run(async()=>{const scenario=$('scenario').value,result=await api('/api/simulate',{authenticated:true,directory_available:scenario!=='offline',account_enabled:scenario!=='disabled',domain_device:$('sim-identity-type').value==='computer'&&scenario!=='outside',account_kind:$('sim-identity-type').value,group_sids:[...$('sim-group').selectedOptions].map(o=>o.value),access_type:'wired',nas_ip:state.config?.radius_clients?.[0]?.ip||'192.0.2.2',eap_method:scenario==='wrong-eap'?'PEAP-MSCHAPV2':'EAP-TLS'});$('result').textContent='YALNIZ SİMÜLASYON • Ağda uygulanmaz\n\n'+JSON.stringify(result,null,2);}));
$('sim-group-search').addEventListener('click',()=>run(()=>loadGroups('sim')));
function directoryFormConnection(){return {dc_fqdn:$('ad-host').value.trim(),username:$('ad-user').value.trim(),password:$('ad-password').value,search_base:$('ad-ou').value.trim()};}
$('directory-save').addEventListener('click',()=>run(async()=>{const connection=directoryFormConnection(),domain=state.directory_context.domain;if(connection.username.split('@').length!==2||connection.username.split('@')[1].toLowerCase()!==domain)throw new Error('Kullanıcı adını kullanici@'+domain+' biçiminde girin.');const settings={...connection,name:$('ad-name').value.trim(),sync_minutes:Number($('ad-sync-minutes').value),check_minutes:Number($('ad-check-minutes').value),automatic_sync:$('ad-auto').checked};directoryBusy=true;applyPermissions();message('LDAP bağlantısı kaydediliyor…');try{directorySettings=await api('/api/directory/settings',{expected_revision:state.revision,settings});await refresh();await loadDirectorySettings();message('LDAP bağlantısı ve OU kapsamı kaydedildi. Şimdi eşitle düğmesiyle seçilen konumları okuyabilirsiniz.');}finally{connection.password='';settings.password='';$('ad-password').value='';directoryBusy=false;applyPermissions();}}));
for(const [id,path,success] of [['directory-connectivity','connectivity','LDAP sunucusuna 389 üzerinden erişildi. Kullanıcı bilgileri ayrıca test edilebilir.'],['directory-test-credentials','test-credentials','Kullanıcı bilgileri ve seçilen OU kapsamı doğrulandı.']])$(id).addEventListener('click',()=>run(async()=>{directoryBusy=true;applyPermissions();const connection=path==='connectivity'?{dc_fqdn:$('ad-host').value.trim()}:directoryFormConnection();message('LDAP bağlantısı test ediliyor…');try{await api('/api/directory/'+path,{expected_revision:state.revision,connection});await refresh();message(success);}finally{if('password' in connection){connection.password='';$('ad-password').value='';}directoryBusy=false;applyPermissions();}}));
$('directory-sync').addEventListener('click',()=>run(async()=>{directoryBusy=true;applyPermissions();message('Kayıtlı bağlantıyla AD okunuyor…');try{await api('/api/directory/sync',{expected_revision:state.revision});await refresh();catalogOffsets.users=0;catalogOffsets.groups=0;catalogOffsets.computers=0;if(can('directory.catalog'))await loadDirectory();if(can('policies.rules'))await loadGroups();message('AD eşitlendi. Kullanıcılar ve üyelikler güncellendi.');}finally{directoryBusy=false;renderDirectoryStatus();renderOverview();applyPermissions();}}));
for(const kind of ['users','groups','computers']){const prefix='directory-'+kind;$(prefix+'-search').addEventListener('click',()=>run(async()=>{catalogOffsets[kind]=0;await loadCatalogKind(kind);}));$(prefix+'-query').addEventListener('keydown',event=>{if(event.key==='Enter'){event.preventDefault();$(prefix+'-search').click();}});$(prefix+'-previous').addEventListener('click',()=>run(async()=>{catalogOffsets[kind]=Math.max(0,catalogOffsets[kind]-100);await loadCatalogKind(kind);}));$(prefix+'-next').addEventListener('click',()=>run(async()=>{catalogOffsets[kind]+=100;await loadCatalogKind(kind);}));}
$('detail-close').addEventListener('click',()=>{$('directory-detail').close();detailRequest++;});$('directory-detail').addEventListener('close',()=>{detailRequest++;});$('detail-search').addEventListener('click',()=>run(async()=>{detailOffset=0;await loadDetail();}));$('detail-query').addEventListener('keydown',event=>{if(event.key==='Enter'){event.preventDefault();$('detail-search').click();}});$('detail-previous').addEventListener('click',()=>run(async()=>{detailOffset=Math.max(0,detailOffset-100);await loadDetail();}));$('detail-next').addEventListener('click',()=>run(async()=>{detailOffset+=100;await loadDetail();}));
$('new-user').addEventListener('click',()=>editUser());$('new-profile').addEventListener('click',()=>editProfile());$('cancel-user').addEventListener('click',()=>{$('admin-user-form').hidden=true;$('admin-password').value='';});$('cancel-profile').addEventListener('click',()=>{$('admin-profile-form').hidden=true;});$('admin-profile-mode').addEventListener('change',profileMode);
$('admin-user-form').addEventListener('submit',event=>{event.preventDefault();run(async()=>{const password=$('admin-password').value;if((!editingUser&&!password)||(password&&password.length<8))throw new Error('Yeni parola en az 8 karakter olmalı.');try{await api('/api/system/users/save',{expected_revision:systemState.revision,user:{id:editingUser,username:$('admin-username').value.trim(),password,profile_id:$('admin-user-profile').value,enabled:$('admin-user-enabled').checked}});$('admin-user-form').hidden=true;if(editingUser===session.user.id){lock();message('Hesap güncellendi. Yeniden giriş yapın.');}else{await loadSystem();message('Kullanıcı kaydedildi.');}}finally{$('admin-password').value='';}});});
$('admin-profile-form').addEventListener('submit',event=>{event.preventDefault();run(async()=>{const grants={};document.querySelectorAll('[data-resource]').forEach(x=>grants[x.dataset.resource]=x.value);await api('/api/system/profiles/save',{expected_revision:systemState.revision,profile:{id:editingProfile,name:$('admin-profile-name').value.trim(),mode:$('admin-profile-mode').value,grants}});$('admin-profile-form').hidden=true;await refresh();await loadSystem();message('Profil kaydedildi.');});});

function adHealthText(code){return ({AD_CREDENTIALS_REJECTED:'AD kayıtlı kullanıcı bilgilerini kabul etmedi; parola, hesap kilidi veya hesap durumunu kontrol edin.',AD_TIMEOUT:'AD bağlantısı zaman aşımına uğradı.',AD_DNS_FAILED:'AD sunucusunun DNS adı çözümlenemedi.',SECRET_STORE_UNAVAILABLE:'Kayıtlı AD parolası açılamadı.'}[code])||'AD bağlantı kontrolü başarısız: '+code+'.';}
async function loadDirectorySettings(){if(!can('directory.connection'))return;const request=++directoryRequest;directoryLoading=true;applyPermissions();try{const d=await api('/api/directory/settings');if(request!==directoryRequest)return;directorySettings=d;for(const [id,key]of [['ad-name','name'],['ad-host','dc_fqdn'],['ad-user','username'],['ad-sync-minutes','sync_minutes'],['ad-check-minutes','check_minutes']])$(id).value=d[key];$('ad-auto').checked=d.automatic_sync;$('ad-ou').value=d.search_base;$('ad-credential-status').textContent=d.credentials_saved?'Parola korumalı kaydedilmiş. Boş bırakırsanız korunur.':'Henüz bağlantı parolası kaydedilmedi.';}finally{if(request===directoryRequest){directoryLoading=false;applyPermissions();}}}

function renderVlans(){const select=$('policy-vlan'),previous=select.value;select.replaceChildren();const empty=document.createElement('option');empty.value='';empty.textContent='VLAN seçin';select.append(empty);for(const v of networkState?.vlans||[]){const o=document.createElement('option');o.value=String(v.id);o.textContent=v.name+' — VLAN '+v.id;select.append(o);}select.value=previous;const parent=$('vlan-list');parent.replaceChildren();for(const v of networkState?.vlans||[]){const row=document.createElement('div');row.className='policy-row';const label=document.createElement('span');label.textContent=v.name+' — VLAN '+v.id+(v.description?' • '+v.description:'');row.append(label);if(can('network.vlans',true)){const edit=document.createElement('button');edit.textContent='Düzenle';edit.addEventListener('click',()=>{editingVlan=v.id;$('vlan-id').value=v.id;$('vlan-name').value=v.name;$('vlan-description').value=v.description;});const remove=document.createElement('button');remove.textContent='Sil';remove.addEventListener('click',()=>run(()=>saveVlans(networkState.vlans.filter(x=>x.id!==v.id))));row.append(edit,remove);}parent.append(row);}if(!networkState?.vlans?.length)parent.textContent='Henüz VLAN tanımlanmadı.';}
function radiusPayload(clients=networkState.radius_clients){return clients.map(x=>({name:x.name,ip:x.ip,access_type:x.access_type||'wired',secret:x.secret||''}));}
async function saveVlans(vlans){await api('/api/network/vlans',{expected_revision:state.revision,vlans});await refresh();await loadNetwork();message('VLAN tanımları kaydedildi.');}
async function saveRadius(clients=networkState.radius_clients){await api('/api/network/radius',{expected_revision:state.revision,radius_clients:radiusPayload(clients),authentication_port:Number($('radius-auth-port').value),accounting_port:Number($('radius-account-port').value)});await refresh();fillConfig();await loadNetwork();message('RADIUS ayarları kaydedildi. Cihaz ayarlarını manuel uygulayın.');}
function renderRadius(){if(!networkState?.radius_clients)return;$('radius-auth-port').value=networkState.authentication_port;$('radius-account-port').value=networkState.accounting_port;const parent=$('radius-list');parent.replaceChildren();for(const c of networkState.radius_clients){const row=document.createElement('div');row.className='policy-row';const label=document.createElement('span');label.textContent=c.name+' • '+c.ip+' • '+(c.access_type==='wireless'?'Kablosuz':'Kablolu')+' • '+(c.secret_saved?'Shared secret kaydedilmiş':'Shared secret gerekli');row.append(label);if(can('network.radius',true)){const edit=document.createElement('button');edit.textContent='Düzenle';edit.addEventListener('click',()=>{editingRadius=c.ip;$('radius-name').value=c.name;$('radius-ip').value=c.ip;$('radius-access-type').value=c.access_type||'wired';$('radius-secret').value='';});const reveal=document.createElement('button');reveal.textContent='Shared secret göster';reveal.disabled=!c.secret_saved;reveal.addEventListener('click',()=>run(async()=>{const v=await api('/api/network/secret/reveal',{ip:c.ip});editingRadius=c.ip;$('radius-name').value=c.name;$('radius-ip').value=c.ip;$('radius-access-type').value=c.access_type||'wired';$('radius-secret').value=v.secret;$('radius-secret').type='text';}));const remove=document.createElement('button');remove.textContent='Sil';remove.addEventListener('click',()=>run(()=>saveRadius(networkState.radius_clients.filter(x=>x.ip!==c.ip))));row.append(edit,reveal,remove);}parent.append(row);}$('radius-instructions').textContent='Switch/AP üzerinde:\nRADIUS Server: ΛuthWire sunucusunun ağ IP adresi ('+(state.config?.appliance_fqdn||'kurulumda tanımlayın')+')\nAuthentication: UDP '+networkState.authentication_port+'\nAccounting: UDP '+networkState.accounting_port+'\nShared secret: cihaz için kaydettiğiniz aynı değer\nPanel adresi 127.0.0.1:8765 RADIUS adresi değildir.';}
async function loadNetwork(){if(!['network.vlans','network.radius','policies.rules'].some(r=>can(r)))return;const request=++networkRequest;networkLoading=true;applyPermissions();try{const value=await api('/api/network');if(request!==networkRequest)return;networkState=value;renderVlans();renderRadius();renderPolicies();}finally{if(request===networkRequest){networkLoading=false;applyPermissions();}}}
$('vlan-form').addEventListener('submit',event=>{event.preventDefault();run(async()=>{const v={id:Number($('vlan-id').value),name:$('vlan-name').value.trim(),description:$('vlan-description').value.trim()};if(networkState.vlans.some(x=>x.id===v.id&&x.id!==editingVlan))throw new Error('Bu VLAN ID zaten tanımlı.');await saveVlans([...networkState.vlans.filter(x=>x.id!==editingVlan),v]);editingVlan=null;$('vlan-form').reset();});});
$('vlan-cancel').addEventListener('click',()=>{editingVlan=null;$('vlan-form').reset();});
$('radius-form').addEventListener('submit',event=>{event.preventDefault();run(async()=>{const c={name:$('radius-name').value.trim(),ip:$('radius-ip').value.trim(),access_type:$('radius-access-type').value,secret:$('radius-secret').value};if(networkState.radius_clients.some(x=>x.ip===c.ip&&x.ip!==editingRadius))throw new Error('Bu kaynak IP zaten tanımlı.');if(!c.secret&&!networkState.radius_clients.some(x=>x.ip===c.ip&&x.secret_saved))throw new Error('Bu cihaz için shared secret girin veya oluşturun.');try{await saveRadius([...networkState.radius_clients.filter(x=>x.ip!==editingRadius),c]);editingRadius='';$('radius-form').reset();}finally{c.secret='';$('radius-secret').value='';$('radius-secret').type='password';}});});
$('radius-ports-form').addEventListener('submit',event=>{event.preventDefault();run(()=>saveRadius());});
$('radius-cancel').addEventListener('click',()=>{editingRadius='';$('radius-form').reset();$('radius-secret').type='password';});
$('radius-generate').addEventListener('click',()=>run(async()=>{$('radius-secret').value=(await api('/api/network/secret/generate',{})).secret;$('radius-secret').type='text';}));
$('radius-show').addEventListener('click',()=>{$('radius-secret').type=$('radius-secret').type==='password'?'text':'password';});
async function pollState(){
  if(!session||booting||loginBusy||pollBusy||directoryBusy||document.hidden||!state)return;
  pollBusy=true;
  try{
    const fresh=await api('/api/state');
    const changed=fresh.directory_public?.synced_at!==state?.directory_public?.synced_at;
    state=fresh;renderDirectoryStatus();renderPolicies();
    $('revision').textContent='Kayıt sürümü '+state.revision;
    if(setupBaseRevision!==null&&!setupSaving&&!setupHasEdits()&&!setupAwaitingRead)fillConfig({force:true});else setupControls();
    if(changed){groupNames.clear();if(!$('identities').hidden&&can('directory.catalog'))await loadDirectory();if(!$('policies').hidden&&can('policies.rules'))await loadGroups();if(!$('simulate').hidden&&can('simulate.scenarios'))await loadGroups('sim');}
  }finally{pollBusy=false;}
}
setInterval(()=>run(pollState),15000);

$('unlock').disabled=true;applyPermissions();restorePanel();

// Privileged HTTPS enrollment. Passwords never persist in browser storage.
const pkiErrors={PKI_HTTPS_REQUIRED:'Sertifika işlemleri için HTTPS panelini kullanın.',PKI_OPERATION_FAILED:'CA işlemi tamamlanamadı. CA parolasını, mevcut CA durumunu ve girişleri kontrol edin.',CSR_INVALID:'Geçerli imzalı, uzantısız PEM CSR gerekli. SAN/EKU/CA alanlarını kaldırın.',CSR_ALREADY_USED:'Bu CSR veya anahtar daha önce kullanılmış. Endpoint üzerinde yeni anahtar ve CSR oluşturun.',ENROLLMENT_LOGIN_FORMAT:'samAccountName@kayıtlı-domain biçimini kullanın; kullanıcı adı 1–20 harf/rakam/nokta/tire/alt çizgi olabilir.',ENROLLMENT_AUTHENTICATION_FAILED:'Kullanıcının AD kimliği doğrulanamadı. Hesabı, parolayı ve Kerberos erişimini kontrol edin; otomatik tekrar yapılmadı.',ENROLLMENT_IDENTITY_REJECTED:'Canlı AD hesabı bulunamadı, etkin değil veya doğrulanmış kullanıcı kimliğiyle eşleşmedi.',ENROLLMENT_DIRECTORY_UNAVAILABLE:'Canlı AD yetki kontrolü tamamlanamadı. Sertifika üretilmedi.',ENROLLMENT_BUSY:'Bir sertifika işlemi devam ediyor.',ENROLLMENT_RETRY_LATER:'Son kayıt denemesinden sonra 30 saniye bekleyin. Otomatik yeniden deneme yapılmaz.'};
function clearPKISecrets(){for(const id of ['pki-password','pki-confirm','pki-user-password','device-signer-password'])$(id).value='';}
function pkiControls(){const write=can('certificates.authority',true),ready=!!state?.pki_public?.initialized;if(!write)pkiDrawer='';$('pki-write').hidden=!write||!pkiDrawer;document.body.classList.toggle('pki-drawer-open',write&&!!pkiDrawer);for(const input of $('pki-write').querySelectorAll('input,textarea,select,button'))input.disabled=!write||pkiBusy;for(const id of ['pki-download-root','pki-download-issuer','pki-download-crl'])$(id).disabled=!ready;for(const id of ['pki-new','pki-open-crl','pki-open-revoke']){$(id).hidden=!write;$(id).disabled=!write||!ready||pkiBusy;}$('pki-open-init').hidden=!write||ready;$('pki-open-init').disabled=!write||pkiBusy;for(const [id,action]of [['pki-init-form','initialize'],['pki-user-form','user'],['pki-revoke-form','revoke'],['pki-crl-form','crl']])$(id).hidden=pkiDrawer!==action||(action==='initialize'&&ready);if(pkiDrawer==='initialize'&&ready)closePKIDrawer();}
function downloadPEM(name,pem){const blob=new Blob([pem],{type:'application/x-pem-file'}),url=URL.createObjectURL(blob),a=document.createElement('a');a.href=url;a.download=name;a.click();URL.revokeObjectURL(url);}
async function archiveCertificate(cert){if(!confirm('Bu iptal edilmiş sertifika panel listelerinden kaldırılsın mı? CRL ve denetim kaydı korunur.'))return;await api('/api/pki/archive',{serial:cert.serial});pkiOffset=0;await loadCertificates();if(typeof loadDevices==='function')await loadDevices();if(typeof loadUserEnrollment==='function'&&ueState)await loadUserEnrollment(ueOffset,true);message('İptal edilmiş sertifika panelden kaldırıldı. CRL ve audit kaydı korunuyor.');}
async function loadCertificates(){if(!can('certificates.authority'))return;const request=++pkiRequest,page=await api('/api/pki/certificates?offset='+pkiOffset);if(request!==pkiRequest)return;pkiRows=page.items;renderCertificateRows();$('pki-count').textContent=page.total+' sertifika';$('pki-previous').disabled=pkiOffset===0;$('pki-next').disabled=pkiOffset+page.items.length>=page.total;pkiControls();}
async function pkiAction(path,data){if(pkiBusy)return;pkiBusy=true;pkiControls();message('Sertifika işlemi yürütülüyor…');try{data.ca_password=$('pki-password').value;const value=await api(path,data);if(value.certificate)downloadPEM('authwire-'+value.serial+'.pem',value.certificate);await refresh();pkiOffset=0;await loadCertificates();closePKIDrawer();message('Sertifika işlemi tamamlandı. RADIUS hizmeti henüz etkin değil.');}catch(error){const code=error.message;throw new Error(pkiErrors[code]||code);}finally{for(const name of ['ca_password','password','confirm'])if(name in data)data[name]='';clearPKISecrets();pkiBusy=false;pkiControls();}}
$('pki-init-form').addEventListener('submit',event=>{event.preventDefault();run(()=>pkiAction('/api/pki/initialize',{confirm:$('pki-confirm').value}));});
$('pki-user-form').addEventListener('submit',event=>{event.preventDefault();run(()=>pkiAction('/api/pki/enroll-user',{csr:$('pki-csr').value,username:$('pki-username').value.trim(),password:$('pki-user-password').value,expected_revision:state.revision,days:Number($('pki-days').value)}));});
$('pki-revoke-form').addEventListener('submit',event=>{event.preventDefault();if(confirm('Bu sertifika iptal edilsin mi? İptal geri alınamaz.'))run(()=>pkiAction('/api/pki/revoke',{serial:$('pki-revoke-serial').value.trim(),reason:$('pki-reason').value}));});
$('pki-crl-refresh').addEventListener('click',()=>run(()=>pkiAction('/api/pki/refresh-crl',{})));
for(const [id,name]of [['pki-download-root','root-ca.pem'],['pki-download-issuer','issuer-ca.pem'],['pki-download-crl','issuer-crl.pem']])$(id).addEventListener('click',()=>run(async()=>{const value=await api('/api/pki/public?name='+name);downloadPEM(name,value.pem);}));
$('pki-previous').addEventListener('click',()=>run(async()=>{pkiOffset=Math.max(0,pkiOffset-100);await loadCertificates();}));$('pki-next').addEventListener('click',()=>run(async()=>{pkiOffset+=100;await loadCertificates();}));

// Presentation-only controls reuse the existing authenticated APIs.
function setPKITab(tab){if(tab==='distribution'&&typeof loadDeployment==='function')loadDeployment().catch(()=>{});pkiTab=tab;closePKIDrawer();$('device-signer-password').value='';document.querySelectorAll('[data-pki-tab]').forEach(x=>{const selected=x.dataset.pkiTab===tab;x.setAttribute('aria-selected',String(selected));x.tabIndex=selected?0:-1;});for(const name of ['bulk','user-profiles','user-enrollments','distribution','devices','users','authority','revocations'])$('pki-panel-'+name).hidden=name!==tab;if(typeof openUserEnrollment==='function')openUserEnrollment(tab);}
function closePKIDrawer(){pkiDrawer='';$('pki-feedback').textContent='';pkiFileGeneration++;clearPKISecrets();$('pki-csr').value='';$('pki-csr-file').value='';$('pki-file-feedback').textContent='';$('pki-username').value='';$('pki-write').hidden=true;document.body.classList.remove('pki-drawer-open');}
function openPKIDrawer(action){if(!can('certificates.authority',true)||pkiBusy)return;if(action!=='initialize'&&!state?.pki_public?.initialized)return;closePKIDrawer();pkiDrawer=action;$('pki-drawer-title').textContent={user:'Yeni kullanıcı sertifikası',initialize:'Dahili CA oluştur',revoke:'Sertifika iptali',crl:'İptal listesini yenile'}[action];pkiControls();$('pki-password').focus();}
function renderCertificateRows(){const parent=$('pki-certificates');parent.replaceChildren();const query=$('pki-search').value.trim().toLocaleLowerCase('tr');const items=pkiRows.filter(cert=>[cert.serial,({user:'AD kullanıcı',computer:'AD bilgisayar'}[cert.kind]||'RADIUS sunucusu'),({valid:'Geçerli',revoked:'İptal edildi',expired:'Süresi doldu'}[cert.status]||cert.status)].join(' ').toLocaleLowerCase('tr').includes(query));for(const cert of items){const row=document.createElement('div');row.className='certificate-row';for(const value of [({user:'AD kullanıcı',computer:'AD bilgisayar'}[cert.kind]||'RADIUS sunucusu'),cert.serial,cert.not_after]){const cell=document.createElement('span');cell.textContent=value;row.append(cell);}const status=document.createElement('span');status.className='certificate-status '+({valid:'valid',revoked:'revoked',expired:'expired'}[cert.status]||'');status.textContent=({valid:'Geçerli',revoked:'İptal edildi',expired:'Süresi doldu'}[cert.status]||cert.status);row.append(status);const actions=document.createElement('div');actions.className='certificate-actions';const download=document.createElement('button');download.textContent='İndir';download.addEventListener('click',()=>run(async()=>{const value=await api('/api/pki/certificate?serial='+encodeURIComponent(cert.serial));downloadPEM('authwire-'+cert.serial+'.pem',value.pem);}));actions.append(download);if(can('certificates.authority',true)&&cert.status!=='revoked'){const revoke=document.createElement('button');revoke.textContent='İptal';revoke.className='danger';revoke.addEventListener('click',()=>{openPKIDrawer('revoke');$('pki-revoke-serial').value=cert.serial;});actions.append(revoke);}if(can('certificates.authority',true)&&cert.status==='revoked'){const archive=document.createElement('button');archive.textContent='Panelden kaldır';archive.addEventListener('click',()=>run(()=>archiveCertificate(cert)));actions.append(archive);}row.append(actions);parent.append(row);}if(!items.length){const empty=document.createElement('div');empty.className='empty-state';const symbol=document.createElement('div');symbol.className='empty-symbol';symbol.setAttribute('aria-hidden','true');symbol.textContent='◇';const title=document.createElement('h3');title.textContent=query?'Aramada sonuç bulunamadı':'Henüz sertifika yok';const note=document.createElement('p');note.textContent=query?'Arama bu sayfadaki kayıtları kapsar.':'İstemcinin CSR dosyası ve AD kimliği doğrulandıktan sonra sertifika burada listelenir.';empty.append(symbol,title,note);if(!query&&can('certificates.authority',true)){const add=document.createElement('button');add.textContent=state?.pki_public?.initialized?'Yeni sertifika':'Önce CA oluştur';add.className='primary';add.disabled=pkiBusy;add.addEventListener('click',()=>openPKIDrawer(state?.pki_public?.initialized?'user':'initialize'));empty.append(add);}parent.append(empty);}}
document.querySelectorAll('[data-open-view]').forEach(button=>button.addEventListener('click',()=>showView(button.dataset.openView)));
document.querySelectorAll('[data-pki-tab]').forEach(button=>{button.addEventListener('click',()=>setPKITab(button.dataset.pkiTab));button.addEventListener('keydown',event=>{const names=['bulk','user-profiles','user-enrollments','distribution','devices','users','authority','revocations'];let index=names.indexOf(button.dataset.pkiTab);if(event.key==='ArrowRight')index=(index+1)%names.length;else if(event.key==='ArrowLeft')index=(index+names.length-1)%names.length;else if(event.key==='Home')index=0;else if(event.key==='End')index=names.length-1;else return;event.preventDefault();setPKITab(names[index]);$('pki-tab-'+names[index]).focus();});});
$('pki-new').addEventListener('click',()=>openPKIDrawer('user'));$('pki-open-init').addEventListener('click',()=>openPKIDrawer('initialize'));$('pki-open-revoke').addEventListener('click',()=>openPKIDrawer('revoke'));$('pki-open-crl').addEventListener('click',()=>openPKIDrawer('crl'));$('pki-close').addEventListener('click',()=>{closePKIDrawer();$('pki-new').focus();});$('pki-authority-link').addEventListener('click',()=>setPKITab('authority'));$('pki-search').addEventListener('input',renderCertificateRows);
document.addEventListener('keydown',event=>{if(event.key==='Escape'&&pkiDrawer&&!pkiBusy){closePKIDrawer();$('pki-new').focus();}});
$('pki-csr-file').addEventListener('change',()=>run(async()=>{const file=$('pki-csr-file').files[0],generation=++pkiFileGeneration,auth=authGeneration;$('pki-csr').value='';$('pki-file-feedback').textContent='';if(!file)return;if(file.size>65536)throw new Error('CSR dosyası en fazla 64 KB olabilir.');const content=await file.text();if(generation!==pkiFileGeneration||auth!==authGeneration||pkiDrawer!=='user')return;if(content.includes('PRIVATE KEY')||!content.includes('-----BEGIN CERTIFICATE REQUEST-----')||!content.includes('-----END CERTIFICATE REQUEST-----')){$('pki-csr-file').value='';throw new Error('Yalnız PEM CSR dosyası seçin; özel anahtar yüklenmez.');}$('pki-csr').value=content;$('pki-file-feedback').textContent='CSR dosyası forma alındı. İmza ve içerik sertifika oluşturulurken doğrulanır.';message('CSR dosyası forma alındı.');}));

function renderOverview(){const d=state?.directory_public,counts=d?.counts,visible=can('directory.catalog')||can('directory.connection');$('overview-users').textContent=visible&&d?.catalog_available?String(counts?.users??0):'—';$('overview-groups').textContent=visible&&d?.catalog_available?String(counts?.groups??0):'—';$('identity-users-total').textContent=can('directory.catalog')&&d?.catalog_available?String(counts?.users??0):'—';$('identity-groups-total').textContent=can('directory.catalog')&&d?.catalog_available?String(counts?.groups??0):'—';$('identity-computers-total').textContent=can('directory.catalog')&&d?.catalog_available?String(counts?.computers??0):'—';$('overview-policies').textContent=can('policies.rules')?String(state?.policies?.length??0):'—';const statuses=[['journey-config',can('setup.directory')||can('directory.connection'),!!state?.directory_context?.configured,'Temel kayıt hazır','Hazırlanacak'],['journey-users',can('directory.catalog'),!!d?.catalog_available,'Dizin okundu','Okuma bekliyor'],['journey-policies',can('policies.rules'),!!state?.policies?.length,'Kurallar kayıtlı','Hazırlanacak']];for(const [id,allowed,ready,yes,no]of statuses){$(id).textContent=allowed?(ready?yes:no):'Yetki yok';$(id).classList.toggle('done',allowed&&ready);}const health=state?.directory_health,authority=state?.pki_public;
$('overview-directory-row').hidden=!visible;
$('overview-authority-row').hidden=!can('certificates.authority');
$('overview-computers').textContent='AD bilgisayarları: '+(can('directory.catalog')&&d?.catalog_available?String(counts?.computers??0):'—');
const dirBadge=$('overview-directory-health');dirBadge.textContent=health?.state==='error'?'Kontrol gerekli':d?.catalog_available?'Dizin okundu':'Bekliyor';dirBadge.dataset.status=health?.state==='error'?'error':d?.catalog_available?'ready':'pending';
$('overview-directory-detail').textContent=visible&&d?.catalog_available?'Son okuma: '+(d.synced_at||'Zaman bilgisi yok'):'LDAP bağlantısı ve dizin okumasını hazırlayın.';
const caBadge=$('overview-authority-health'),expires=authority?.issuer?.not_after,expiry=expires?Date.parse(expires):NaN,expired=Number.isFinite(expiry)&&expiry<=Date.now();
caBadge.textContent=authority?.initialized?(expired?'Süresi doldu':'CA oluşturuldu'):'Bekliyor';caBadge.dataset.status=authority?.initialized?(expired?'error':'ready'):'pending';
$('overview-authority-detail').textContent=can('certificates.authority')&&authority?.initialized?(Number.isFinite(expiry)?'İmzalayan CA son geçerlilik: '+new Date(expiry).toLocaleDateString('tr-TR'):'Geçerlilik bilgisi yok'):'Sertifika otoritesini hazırlayın.';
}
function setIdentityTab(tab){for(const name of ['users','groups','computers']){const selected=name===tab,button=$('identity-tab-'+name);button.setAttribute('aria-selected',String(selected));button.tabIndex=selected?0:-1;$('identity-panel-'+name).hidden=!selected;}}
document.querySelectorAll('[data-identity-tab]').forEach(button=>{button.addEventListener('click',()=>setIdentityTab(button.dataset.identityTab));button.addEventListener('keydown',event=>{if(!['ArrowLeft','ArrowRight','Home','End'].includes(event.key))return;event.preventDefault();const names=['users','groups','computers'],index=names.indexOf(button.dataset.identityTab);const tab=event.key==='Home'?names[0]:event.key==='End'?names[names.length-1]:names[(index+(event.key==='ArrowRight'?1:names.length-1))%names.length];setIdentityTab(tab);$('identity-tab-'+tab).focus();});});
$('nav-toggle').addEventListener('click',()=>setNavigation(!document.body.classList.contains('nav-open'),{remember:true}));$('nav-scrim').addEventListener('click',()=>{setNavigation(false);$('nav-toggle').focus();});document.addEventListener('keydown',event=>{if(event.key==='Escape'&&document.body.classList.contains('nav-open')&&(window.matchMedia('(max-width:760px)').matches||$('sidebar').contains(document.activeElement))){const groupButton=document.querySelector('.nav-heading[aria-expanded="true"]');if(groupButton){closeNavigationGroups();groupButton.focus();}else{setNavigation(false,{remember:true});$('nav-toggle').focus();}}});

document.querySelectorAll('.nav-group .nav-heading').forEach(button=>button.addEventListener('click',()=>{const open=button.getAttribute('aria-expanded')!=='true';closeNavigationGroups();button.setAttribute('aria-expanded',String(open));$(button.getAttribute('aria-controls')).hidden=!open;if(open)positionNavigationMenu(button);}));
document.addEventListener('click',event=>{if(!$('sidebar').contains(event.target))closeNavigationGroups();});
document.addEventListener('keydown',event=>{if(event.key==='Escape'){const button=document.querySelector('.nav-heading[aria-expanded="true"]');if(button){closeNavigationGroups();button.focus();}}});
let desktopNavigationOpen=true;
function restoreNavigation({fresh=false}={}){if(fresh)desktopNavigationOpen=true;setNavigation(!!session&&!document.body.classList.contains('auth-locked')&&(fresh||!window.matchMedia('(max-width:760px)').matches&&desktopNavigationOpen));}
window.matchMedia('(max-width:760px)').addEventListener('change',restoreNavigation);restoreNavigation();


function positionNavigationMenu(button){
 if(document.body.classList.contains('linear-navigation'))return;
 const menu=$(button.getAttribute('aria-controls'));if(menu.hidden)return;
 const rect=button.getBoundingClientRect(),width=Math.min(248,innerWidth-24);
 menu.style.setProperty('--menu-width',width+'px');
 const height=Math.min(menu.scrollHeight,innerHeight-24),beside=rect.right+width+18<=innerWidth;
 let left=beside?rect.right+12:Math.max(12,Math.min(rect.left,innerWidth-width-12));
 let top=beside?Math.max(12,Math.min(rect.top,innerHeight-height-12)):rect.bottom+10;
 if(!beside&&top+height>innerHeight-12)top=Math.max(12,rect.top-height-10);
 menu.style.setProperty('--menu-left',Math.round(left)+'px');menu.style.setProperty('--menu-top',Math.round(top)+'px');
 menu.style.setProperty('--menu-arrow',Math.max(16,Math.min(height-16,rect.top+rect.height/2-top))+'px');
 menu.dataset.placement=beside?'beside':'below';
}
function repositionNavigationMenu(){const button=document.querySelector('.nav-heading[aria-expanded="true"]');if(button)positionNavigationMenu(button);}
window.addEventListener('resize',repositionNavigationMenu);$('sidebar').addEventListener('scroll',repositionNavigationMenu,{passive:true});
document.querySelectorAll('.orbit-node').forEach(button=>button.addEventListener('transitionend',repositionNavigationMenu));

