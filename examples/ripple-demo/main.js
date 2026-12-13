import * as T from 'three'
import {OrbitControls} from 'three/addons/controls/OrbitControls.js'
import {RoomEnvironment} from 'three/addons/environments/RoomEnvironment.js'
import {RoundedBoxGeometry} from 'three/addons/geometries/RoundedBoxGeometry.js'
const $=s=>document.querySelector(s), now=()=>performance.now()
async function init(){
 const decoder=new TextDecoder()
 let e, text='', consume=()=>{}
 const mod=await WebAssembly.instantiate(Uint8Array.from(atob('WASM_DATA'),c=>c.charCodeAt(0)),{env:{
 dcc_instances_v1(p,n,stride){consume(p+8,n,stride)},dcc_geometry_v1(){throw Error("Unexpected geometry")},host_write(fd,p,n){text+=decoder.decode(new Uint8Array(e.memory.buffer,p,n))},host_exit(c){throw Error('WASM '+c)}}})
 e=mod.instance.exports
 const canvas=$('canvas'), renderer=new T.WebGLRenderer({canvas,antialias:true})
 renderer.setPixelRatio(Math.min(devicePixelRatio,1.6))
 renderer.shadowMap.enabled=true
 renderer.shadowMap.type=T.PCFSoftShadowMap
 renderer.toneMapping=T.ACESFilmicToneMapping
 renderer.toneMappingExposure=1.05
 const world=new T.Scene(),cam=new T.OrthographicCamera(-1,1,1,-1,.1,200)
 const control=new OrbitControls(cam,canvas)
 control.enablePan=false; control.minZoom=.55; control.maxZoom=5; control.maxPolarAngle=1.49
 const env=new T.PMREMGenerator(renderer)
 world.environment=env.fromScene(new RoomEnvironment(),.04).texture
 world.environmentIntensity=.62
 world.background=new T.Color('#e7e5de')
 const sun=new T.DirectionalLight(0xffeed8,3.1)
 sun.position.set(-9,14,5);sun.castShadow=true;sun.shadow.mapSize.set(1024,1024)
 sun.shadow.normalBias=.015;sun.shadow.bias=-.00015
 world.add(sun,new T.HemisphereLight(0xe2f2ff,0xded7cb,.44))
 const plane=new T.Mesh(new T.PlaneGeometry(400,400),new T.MeshStandardMaterial({color:0xd1cec3,roughness:.91}))
 plane.rotation.x=-Math.PI/2;plane.receiveShadow=true;world.add(plane)
 const tiles=new T.InstancedMesh(new T.BoxGeometry(),new T.MeshStandardMaterial({metalness:.28,roughness:.27}),40000)
 tiles.receiveShadow=tiles.castShadow=true;tiles.frustumCulled=false;world.add(tiles)
 let dirty=true,draw=true,play=false,t=0,prev=0,pal=0,report='',last=0
 const fields=[['一辺の個数',1,200,1,24],['間隔',.02,.5,.01,.12],['波の高さ',0,4,.05,2.4],['位相',0,6.28,.01,0]]
 const sliders=fields.map(([name,min,max,step,value])=>{
 const label=document.createElement('label')
 label.innerHTML=name+'<output>'+value+'</output><input type="range" min="'+min+'" max="'+max+'" step="'+step+'" value="'+value+'">'
 $('#params').append(label)
 const input=label.querySelector('input')
 input.oninput=()=>{label.querySelector('output').value=input.value;dirty=true}
 return input})
 const colors=[['青磁','#00383d','#28a99a','#fce8ac'],['銅','#411d28','#ca5831','#ffda8a'],['群青','#101532','#465eca','#c4ebff']]
 colors.forEach(([name,a,b,c],i)=>{
 const btn=document.createElement('button');btn.title=name;btn.setAttribute('aria-label',name)
 btn.style.background='linear-gradient(135deg,'+[a,b,c].join(',')+')'
 btn.onclick=()=>{pal=i;dirty=true;tiles.material.metalness=i===1?.78:.28
 for(const el of $('#palette').children)el.setAttribute('aria-pressed',el===btn)}
 $('#palette').append(btn)})
 function toggle(v){play=v;$('#play').textContent=v?'Ⅱ 停止':'▶ 再生'}
 $('#play').onclick=()=>toggle(!play)
 function reset(){
 toggle(false);t=0;sliders.forEach((el,i)=>{el.value=fields[i][4];el.oninput()})
 $('#palette button').click();cam.position.set(26,26,33);cam.zoom=1;control.target.set(0,1.1,0);control.update()
 }
 control.addEventListener('change',()=>draw=true)
 new ResizeObserver(()=>{draw=true}).observe(canvas)
 reset()
 const matrix=new T.Matrix4(),col=new T.Color()
 const height=new T.InstancedBufferAttribute(new Float32Array(40000),1).setUsage(T.DynamicDrawUsage)
 const geo=tiles.geometry.clone()
 geo.setAttribute('tileHeight',height)
 const uni={amp:{value:1},low:{value:new T.Color()},mid:{value:new T.Color()},high:{value:new T.Color()}}
 const fast=new T.InstancedMesh(geo,tiles.material.clone(),40000)
 fast.customDepthMaterial=new T.MeshDepthMaterial({depthPacking:T.RGBADepthPacking})
 for(const m of [fast.material,fast.customDepthMaterial]){
   m.onBeforeCompile=shader=>{
     Object.assign(shader.uniforms,uni)
     shader.vertexShader='attribute float tileHeight; varying float vH;\n'+shader.vertexShader.replace('#include <begin_vertex>', '#include <begin_vertex>\nvH=tileHeight; transformed.y=(transformed.y+0.5)*tileHeight;')
     if(m===fast.material)shader.fragmentShader='uniform vec3 low,mid,high; uniform float amp; varying float vH;\n'+shader.fragmentShader.replace('#include <color_fragment>',`
     float k=clamp((vH-0.5)/max(amp,0.001),0.,1.);
     diffuseColor.rgb *= k<0.64 ? mix(low,mid,k*k/0.4096) : mix(mid,high,pow((k-0.64)/0.36,2.));`)
   }
 }
 fast.castShadow=fast.receiveShadow=true;fast.frustumCulled=false;world.add(fast)
 let layout='',busy=false,span=10,visible=false
 function upload(attr,n){
   attr.clearUpdateRanges();attr.addUpdateRange(0,n*attr.itemSize);attr.needsUpdate=true
 }
 function evaluate(mode,vals,time,verify=false){
   vals.forEach((v,i)=>{if(e.dcc_set_param(i,v,0,0))throw Error('parameter '+i)})
   const n=vals[0]**2, key=vals.slice(0,2).join(), rebuild=layout!==key
   const [low,mid,high]=colors[pal].slice(1).map(x=>new T.Color(x))
   let count=0,prep=0,parsed=0,ref=verify?new Float32Array(n*16):null
   function set(i,h){
     const f=Math.max(0,(h-.5)/Math.max(vals[2],.001))
     tiles.setMatrixAt(i,matrix)
     tiles.setColorAt(i,f<.64?col.lerpColors(low,mid,f*f/.4096):col.lerpColors(mid,high,((f-.64)/.36)**2))
   }
   consume=(p,len,stride)=>{
     count=len
     if(len!==n)throw Error('count')
     if(mode==='B'&&!verify)return
     const begin=now(), a=new Float32Array(e.memory.buffer,p),step=stride/4
     for(let i=0,j=0;i<n;i++,j+=step){
       if(mode==='C'){matrix.fromArray(a,j);set(i,a[j+5])}
       if(mode==='D'){
         if(rebuild)fast.setMatrixAt(i,matrix.makeTranslation(a[j+12],0,a[j+14]))
         height.array[i]=a[j+5]
       }
       if(verify)ref.set(a.subarray(j,j+16),16*i)
     }
     prep=now()-begin
   }
   text=''
   const start=now()
   if((mode==='A'?e.dcc_eval:e.dcc_eval_direct_v1)(time))throw Error('assert')
   const stop=now(), compute=stop-start-prep
   if(mode==='A'){
     const rows=text.split('\n').filter(l=>l.startsWith('instance tile ')).map(l=>l.slice(14).trim().split(/\s+/).map(Number))
     count=rows.length
     const c=now();parsed=c-stop
     rows.forEach((r,i)=>{matrix.fromArray(r);set(i,r[5]);if(verify)ref.set(r,16*i)})
     prep=now()-c
   }
   if(count!==n)throw Error('bad count')
   let bytes=0
   if(mode!=='B'){
     fast.visible=mode==='D';tiles.visible=!fast.visible;visible=true
     span=(vals[0]-1)*(1+vals[1])+1
     if(fast.visible){
       fast.count=n;fast.material.metalness=tiles.material.metalness
       Object.assign(uni.amp,{value:vals[2]})
       uni.low.value.copy(low);uni.mid.value.copy(mid);uni.high.value.copy(high)
       if(rebuild){upload(fast.instanceMatrix,n);layout=key}
       upload(height,n);bytes=n*(rebuild?68:4)
     }else{
       tiles.count=n;upload(tiles.instanceMatrix,n);upload(tiles.instanceColor,n);bytes=n*76
     }
   }
   return {compute,parsed,prep,bytes,ref,n,chars:text.length,elapsed:now()-start}
 }
 function paint(){
   const w=canvas.clientWidth,h=canvas.clientHeight,aspect=w/h
   if(canvas.width!==Math.floor(w*renderer.getPixelRatio())||canvas.height!==Math.floor(h*renderer.getPixelRatio()))renderer.setSize(w,h,false)
   const v=Math.max(span*.72+1.5,span*.85/aspect,4)
   Object.assign(cam,{left:-v*aspect,right:v*aspect,top:v,bottom:-v,far:1000})
   const direction=cam.position.clone().sub(control.target).normalize()
   cam.position.copy(control.target).addScaledVector(direction,Math.max(50,span*2))
   cam.updateProjectionMatrix()
   const d=span*.8+3
   sun.position.set(-d,1.8*d,.6*d)
   Object.assign(sun.shadow.camera,{left:-d,right:d,top:d,bottom:-d,far:5*d})
   sun.shadow.camera.updateProjectionMatrix()
   const start=now();renderer.render(world,cam)
   return now()-start
 }
 const mode=$('#mode'),stats=$('#stats'),results=$('#results')
 mode.onchange=()=>dirty=true
 function frame(ms){
   if(!busy){
     if(play){t+=Math.min(.08,(ms-prev)/1000)*1.8;dirty=true}
     if(dirty){
       const r=evaluate(mode.value,sliders.map(el=>+el.value),t)
       const issue=mode.value==='B'?0:paint()
       if(!play||ms-last>300){
         stats.textContent=r.n+' 個　出力 '+r.chars+' B　属性 '+r.bytes+' B\n評価＋出力 '+r.compute.toFixed(2)+' ms　解析 '+r.parsed.toFixed(2)+' ms\n設定 '+r.prep.toFixed(2)+' ms　描画命令 '+issue.toFixed(2)+' ms'
         last=ms
       }
       dirty=draw=false
     }else if(draw&&visible){paint();draw=false}
   }
   prev=ms;requestAnimationFrame(frame)
 }
 const tick=()=>new Promise(requestAnimationFrame)
 const rows=[]
 const median=a=>a.slice().sort((x,y)=>x-y)[3]
 $('#run').onclick=async()=>{
   busy=true;toggle(false);control.enabled=false;rows.length=0
   document.querySelectorAll('button,input,select').forEach(el=>el.disabled=true)
   try{
     let summary='個数        A       B       C       D\n'
     for(const side of [24,50,100,200]){
       const vals=[side,.5,4,4.97],n=side*side
       results.textContent=summary+n+' 個を検証中…'
       await tick()
       const base=evaluate('A',vals,0,true).ref
       for(const k of 'BCD'){
         const ref=evaluate(k,vals,0,true).ref
         if(!ref.every((x,i)=>Math.abs(x-base[i])<=1e-5))throw Error('matrix '+k)
         if(k==='C'&&!tiles.instanceMatrix.array.subarray(0,n*16).every((x,i)=>x===ref[i]))throw Error('C')
         if(k==='D')for(let i=0;i<n;i++){
           const j=i*16, h=height.array[i]
           if(h!==ref[j+5]||h/2!==ref[j+13]||fast.instanceMatrix.array[j+12]!==ref[j+12]||fast.instanceMatrix.array[j+14]!==ref[j+14])throw Error('D')
         }
       }
       for(let round=-1;round<7;round++){
         results.textContent=summary+n+' 個　'+(round<0?'準備中':(round+1)+' / 7')
         for(let i=0;i<4;i++){
           const k='ABCD'[(i+round+1)%4]
           await tick()
           const r=evaluate(k,vals,round*.25)
           const issue=k==='B'?0:paint()
           if(round>=0)rows.push({n,mode:k,round,eval_ms:r.compute,parse_ms:r.parsed,prepare_ms:r.prep,submit_ms:issue,total_ms:r.elapsed+issue,text_B:r.chars,attribute_B:r.bytes})
         }
       }
       summary+=String(n).padEnd(6)+[...'ABCD'].map(k=>median(rows.filter(x=>x.n===n&&x.mode===k).map(x=>x.total_ms)).toFixed(2).padStart(8)).join('')+'\n'
     }
     results.textContent=summary+'全サイズの行列を照合済み'
     window.samples=rows
   }catch(err){results.textContent+=String(err);console.error(err)}
   finally{busy=false;control.enabled=true;dirty=true;document.querySelectorAll('button,input,select').forEach(el=>el.disabled=false)}
 }
 $('#csv').onclick=()=>{
   if(!rows.length)return
   const a=document.createElement('a')
   a.href=URL.createObjectURL(new Blob([[Object.keys(rows[0]),...rows.map(Object.values)].join('\n')],{type:'text/csv'}))
   a.download='ripple.csv';a.click();setTimeout(()=>URL.revokeObjectURL(a.href),1000)
 }
 frame(0)
}
init().catch(err=>{$('#error').textContent=err.message;console.error(err)})
