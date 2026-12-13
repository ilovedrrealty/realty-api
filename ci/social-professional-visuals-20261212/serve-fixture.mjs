// Synthetic-only JSON-shape fixture. No application/backend/database/provider imports.
import http from 'node:http'
import { readFile, realpath, stat } from 'node:fs/promises'
import path from 'node:path'
import { createHash } from 'node:crypto'
const facts = JSON.parse(await readFile('/browser-run/owned.json','utf8'))
const data = JSON.parse(await readFile('/browser-run/fixture-data.json','utf8'))
if (facts.scope !== 'owned-social-professional-visuals' || !/^[a-f0-9]{32}$/.test(facts.nonce)) throw Error('OWNED_SCOPE')
const DASH='http://127.0.0.1:4175', API='http://127.0.0.1:8918', stamp='2026-12-12T00:00:00Z'
const IDs={avatar:'10000000-0000-4000-8000-000000000031',cover:'10000000-0000-4000-8000-000000000032',post:'10000000-0000-4000-8000-000000000033',entry:'10000000-0000-4000-8000-000000000034',project:'10000000-0000-4000-8000-000000000035'}
let photo=null, deniedNetwork=false, deniedProfessional=false, own, professional, writes=[], reads=[], outcomes=[], refused=0, malformed=0, scenarios=0
const clone=value=>JSON.parse(JSON.stringify(value)), page=items=>({items,total:items.length,page:1,page_size:30})
function reset(){deniedNetwork=false;deniedProfessional=false;own={user_code:101,display_name:'Synthetic Coastal Owner',bio:'Synthetic property projects and local community.\nOnly authored profile information.',status_text:'Working on a villa renovation.',visibility:'private',wall_policy:'approval_required',comments_enabled:true,version:1,can_edit:true,avatar_media_id:IDs.avatar,cover_media_id:IDs.cover};professional=clone(data.own_profile_response);writes=[];reads=[];outcomes=[];scenarios++}
reset()
function send(res,status,value,type='application/json'){res.writeHead(status,{'content-type':type,'cache-control':'no-store'});res.end(type==='application/json'?JSON.stringify(value):value)}
async function body(req){let chunks=[],size=0;for await(const chunk of req){size+=chunk.length;if(size>100000)throw Error('BOUNDED_BODY');chunks.push(chunk)}return JSON.parse(Buffer.concat(chunks).toString())}
function canonical(value){return JSON.stringify(value&&typeof value==='object'&&!Array.isArray(value)?Object.fromEntries(Object.keys(value).sort().map(key=>[key,JSON.parse(canonical(value[key]))])):Array.isArray(value)?value.map(item=>JSON.parse(canonical(item))):value)}
function sameKeys(value,keys){return value&&typeof value==='object'&&!Array.isArray(value)&&Object.keys(value).sort().join('|')===[...keys].sort().join('|')}
function journal(method,pathname,value){if(writes.length>=4)throw Error('BOUNDED_WRITES');writes.push({method,path:pathname,sha256:createHash('sha256').update(JSON.stringify(value)).digest('hex')})}
const member=()=>({...own,user_code:102,display_name:'Synthetic Member LongAliasForWrappingOnMobile',status_text:'Member-authored progress and updates.',visibility:'members',can_edit:false,wall_policy:'own_only'})
const post=code=>({id:IDs.entry,profile_user_code:code,author:{user_code:code,display_name:code===101?own.display_name:member().display_name,avatar_media_id:IDs.avatar},body:'Synthetic visible wall update with an authorized photo.',media_ids:[IDs.post],status:'visible',can_moderate:code===101,can_comment:false,created_at:stamp})
const project=()=>({id:IDs.project,listing_id:null,listing_title:'',property_id:'10000000-0000-4000-8000-000000000036',property_title:'Synthetic villa',title:'Synthetic accessible renovation',summary:'Viewer-scoped synthetic project summary.',property_class:'house_villa',service_category_ids:['property_law'],status:'in_progress',version:1,my_role:'viewer',can_manage:false,can_assign:false,can_update:false,progress:{total:4,completed:2,percent:50},created_at:stamp,updated_at:stamp})
function outcomeSurface(p){
 const fixed={'/auth/me':'auth_me','/messaging/unread':'inbox_unread','/professionals/options':'professional_options','/professionals':'professional_list','/professionals/map':'professional_map','/professional-profile':'professional_own','/property-network/me/profile':'network_own','/property-network/profiles':'network_members','/property-network/profiles/102':'network_member'}
 if(fixed[p])return fixed[p]
 if([data.complete_public_projection.id,data.sparse_public_projection.id].some(id=>p==='/professionals/'+id))return 'professional_detail'
 for(const code of ['101','102'])for(const kind of ['posts','projects','history'])if(p==='/property-network/profiles/'+code+'/'+kind)return 'network_'+kind
 for(const kind of ['avatar','cover','post'])if(p==='/property-network/media/'+IDs[kind])return 'media_'+kind
 return 'other_redacted'
}
async function api(req,res){
 const url=new URL(req.url,API),p=url.pathname,m=req.method
 if(!['/health','/__control'].includes(p))res.once('finish',()=>{if(outcomes.length>=1000){malformed++;return}const type=res.getHeader('content-type');outcomes.push({surface:outcomeSurface(p),method:['GET','PUT','OPTIONS'].includes(m)?m:'other_redacted',status:[200,204,400,403,404].includes(res.statusCode)?res.statusCode:0,type:type==='application/json'?'json':type==='image/webp'?'webp':'other_redacted'})})
 if(req.headers.origin){if(req.headers.origin!==DASH){refused++;return send(res,403,{detail:'refused'})}res.setHeader('access-control-allow-origin',DASH);res.setHeader('access-control-allow-credentials','true');res.setHeader('vary','Origin')}
 if(m==='OPTIONS'){res.setHeader('access-control-allow-methods','GET,PUT,POST');res.setHeader('access-control-allow-headers','content-type');return send(res,204,'','text/plain')}
 if(p==='/health'&&m==='GET')return send(res,200,{owned:true})
 if(p==='/__control'&&m==='POST'){
  if(req.headers['x-owned-nonce']!==facts.nonce){refused++;return send(res,403,{detail:'refused'})}
  const input=await body(req)
  if(sameKeys(input,['action'])&&input.action==='reset'){reset();return send(res,200,{owned:true})}
  if(sameKeys(input,['action'])&&input.action==='deny_network'){deniedNetwork=true;return send(res,200,{owned:true})}
  if(sameKeys(input,['action'])&&input.action==='deny_professional'){deniedProfessional=true;return send(res,200,{owned:true})}
  if(sameKeys(input,['action'])&&input.action==='ledger')return send(res,200,{reads,writes,outcomes,refused,malformed})
  if(sameKeys(input,['action','photo'])&&input.action==='photo'&&typeof input.photo==='string'&&input.photo.length<70000){const bytes=Buffer.from(input.photo,'base64');if(bytes.length<1||bytes.length>50000||bytes.subarray(0,4).toString()!=='RIFF'||bytes.subarray(8,12).toString()!=='WEBP')throw Error('WEBP');photo=bytes;return send(res,200,{owned:true})}
  throw Error('FINITE_CONTROL')
 }
 const allowedQuery=new Set(['page','q','limit','offset','category','area','language','provider_kind','property_class','work_scope','map_area','location_status'])
 if([...url.searchParams.keys()].some(k=>!allowedQuery.has(k))||[...url.searchParams.values()].some(v=>v.length>100)){refused++;return send(res,400,{detail:'query'})}
 if(m==='GET'){
  if(reads.length>=1000)throw Error('BOUNDED_READS');reads.push(p)
  if(p==='/auth/me')return send(res,200,{id:'10000000-0000-4000-8000-000000000001',user_code:101,email:'owner@example.com',role:'owner',display_name:'Synthetic Account Identity',phone:'+18095550100'})
  if(p==='/messaging/unread')return send(res,200,{conversations:0,entries:0})
  if(p==='/professionals/options')return send(res,200,data.options_response)
  if(p==='/professionals')return send(res,deniedProfessional?403:200,deniedProfessional?{detail:'denied'}:{items:[data.complete_public_projection,data.sparse_public_projection],total:2,limit:24,offset:0})
  if(p==='/professionals/map')return send(res,deniedProfessional?403:200,deniedProfessional?{detail:'denied'}:{total:2,mapped_total:0,unmapped_total:2,complete:true,areas:[],catalog:{id:'synthetic-area-catalog',reference_country_code:'DO',source_reference:'https://example.com/synthetic-catalog',purpose:'approximate_area_references'}})
  if(p==='/professional-profile')return send(res,deniedProfessional?403:200,deniedProfessional?{detail:'denied'}:professional)
  if(p==='/professionals/'+data.complete_public_projection.id||p==='/professionals/'+data.sparse_public_projection.id)return send(res,deniedProfessional?403:200,deniedProfessional?{detail:'denied'}:p.endsWith(data.complete_public_projection.id)?data.complete_public_projection:data.sparse_public_projection)
  if(p==='/property-network/me/profile')return send(res,deniedNetwork?404:200,deniedNetwork?{detail:'denied'}:own)
  if(p==='/property-network/profiles')return send(res,200,page([member()]))
  if(p==='/property-network/profiles/102')return send(res,deniedNetwork?404:200,deniedNetwork?{detail:'denied'}:member())
  if(p==='/property-network/profiles/101/posts'||p==='/property-network/profiles/102/posts')return send(res,deniedNetwork?404:200,deniedNetwork?{detail:'denied'}:page([post(p.includes('/101/')?101:102)]))
  if(p==='/property-network/profiles/101/projects'||p==='/property-network/profiles/102/projects')return send(res,deniedNetwork?404:200,deniedNetwork?{detail:'denied'}:page([project()]))
  if(p==='/property-network/profiles/101/history'||p==='/property-network/profiles/102/history')return send(res,200,page([]))
  if(Object.values(IDs).slice(0,3).some(id=>p==='/property-network/media/'+id)){if(!photo)throw Error('PHOTO_REQUIRED');return send(res,deniedNetwork?404:200,deniedNetwork?JSON.stringify({detail:'denied'}):photo,deniedNetwork?'application/json':'image/webp')}
  if(p==='/synthetic-professional.webp'){if(!photo)throw Error('PHOTO_REQUIRED');return send(res,200,photo,'image/webp')}
 }
 if(m==='PUT'&&p==='/property-network/me/profile'){
  if(deniedNetwork)return send(res,403,{detail:'denied'})
  const value=await body(req);if(!sameKeys(value,['expected_version','display_name','bio','status_text','visibility','wall_policy','comments_enabled','avatar_media_id','cover_media_id'])||value.expected_version!==own.version||value.display_name!=='Synthetic Updated Owner'||value.bio!==own.bio||value.status_text!==own.status_text||value.visibility!==own.visibility||value.wall_policy!==own.wall_policy||value.comments_enabled!==true||value.avatar_media_id!==IDs.avatar||value.cover_media_id!==IDs.cover)throw Error('EXACT_SOCIAL_WRITE')
  journal(m,p,value);own={...own,display_name:value.display_name,version:own.version+1};return send(res,200,own)
 }
 if(m==='PUT'&&p==='/professional-profile'){
  if(deniedProfessional)return send(res,403,{detail:'denied'})
  const value=await body(req);if(!sameKeys(value,['expected_version','draft'])||value.expected_version!==professional.version||value.draft.business_name!=='Synthetic Updated Professional'||canonical({...value.draft,business_name:professional.draft.business_name})!==canonical(professional.draft))throw Error('EXACT_PROFESSIONAL_WRITE')
  journal(m,p,value);professional={...professional,version:professional.version+1,draft:value.draft};return send(res,200,professional)
 }
 refused++;return send(res,404,{detail:'finite_route_refused'})
}
const servers=[]
for(const [port,handler]of [[8918,api],[4175,async(req,res)=>{
 const url=new URL(req.url,DASH),p=decodeURIComponent(url.pathname)
 if(req.method!=='GET'||url.search&&p.startsWith('/assets/')){refused++;return send(res,404,'','text/plain')}
 if(p==='/__owned-image')return send(res,200,'<!doctype html><html><body>Owned synthetic canvas fixture</body></html>','text/html')
 let file
 if(['/','/property-network','/professional-profile','/professional-directory'].includes(p))file='/dashboard-out/index.html'
 else if(p==='/favicon.ico')file='/dashboard-out/favicon.ico'
 else if(/^\/assets\/[A-Za-z0-9_.-]+\.(?:js|css|png|svg|webp|woff2)$/.test(p))file='/dashboard-out'+p
 else{refused++;return send(res,404,'','text/plain')}
 const resolved=await realpath(file);if(!resolved.startsWith('/dashboard-out/')||(await stat(resolved)).size>15*1024*1024)throw Error('STATIC_SCOPE')
 const ext=path.extname(file),type={'.html':'text/html','.js':'application/javascript','.css':'text/css','.png':'image/png','.svg':'image/svg+xml','.webp':'image/webp','.woff2':'font/woff2','.ico':'image/x-icon'}[ext]
 return send(res,200,await readFile(resolved),type)
}]]){const server=http.createServer((req,res)=>handler(req,res).catch(()=>{malformed++;send(res,400,{detail:'owned_fixture_contract'})}));await new Promise(resolve=>server.listen(port,'127.0.0.1',resolve));servers.push(server)}
let stopping=false
async function stop(){if(stopping)return;stopping=true;for(const server of servers)await new Promise(resolve=>server.close(resolve));console.log('PROFILE_VISUAL_FIXTURE_RESULT '+JSON.stringify({status:refused===0&&malformed===0?'PASS':'FAIL',refused,malformed,scenarios,providers:0}));process.exit(refused||malformed?1:0)}
process.on('SIGTERM',stop);process.on('SIGINT',stop)
