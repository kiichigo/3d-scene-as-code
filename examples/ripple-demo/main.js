import * as T from 'three'
import {OrbitControls} from 'three/addons/controls/OrbitControls.js'
import {RoomEnvironment} from 'three/addons/environments/RoomEnvironment.js'
import {RoundedBoxGeometry} from 'three/addons/geometries/RoundedBoxGeometry.js'
const $=s=>document.querySelector(s)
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
 const plane=new T.Mesh(new T.PlaneGeometry(1200,1200),new T.MeshStandardMaterial({color:0xd1cec3,roughness:.91}))
 plane.rotation.x=-Math.PI/2;plane.receiveShadow=true;world.add(plane)
 let dirty=true,draw=true,play=false,t=0,prev=0,pal=0
 const fields=[['一辺の個数',1,200,1,9],['間隔',.02,.5,.01,.12],['波の高さ',0,4,.05,2.4],['位相',0,6.28,.01,0]]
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
 btn.onclick=()=>{pal=i;dirty=true;fast.material.metalness=i===1?.78:.28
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
 const matrix=new T.Matrix4()
 const height=new T.InstancedBufferAttribute(new Float32Array(40000),1).setUsage(T.DynamicDrawUsage)
 const geo=new T.BoxGeometry()
 geo.setAttribute('tileHeight',height)
 const uni={amp:{value:1},low:{value:new T.Color()},mid:{value:new T.Color()},high:{value:new T.Color()}}
 const fast=new T.InstancedMesh(geo,new T.MeshStandardMaterial({metalness:.28,roughness:.27}),40000)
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
 function upload(attr,n){
   attr.clearUpdateRanges();attr.addUpdateRange(0,n*attr.itemSize);attr.needsUpdate=true
 }
 let layout='',span=10
 function evaluate(){
   const vals=sliders.map(el=>Number(el.value))
   const count=vals[0]**2
   const key=vals.slice(0,2).join()
   const rebuild=key!==layout
   let received=0
   vals.forEach((v,i)=>{if(e.dcc_set_param(i,v,0,0))throw Error('parameter '+i)})
   consume=(ptr,length,stride)=>{
     received+=length
     const data=new Float32Array(e.memory.buffer,ptr)
     for(let i=0,j=0;i<length;i++,j+=stride/4){
       if(rebuild)fast.setMatrixAt(i,matrix.makeTranslation(data[j+12],0,data[j+14]))
       height.array[i]=data[j+5]
     }
   }
   text=''
   if(e.dcc_eval_direct_v1(t)||received!==count)throw Error(text||'Scene evaluation failed')
   span=(vals[0]-1)*(1+vals[1])+1
   fast.count=count
   uni.amp.value=vals[2]
   const [low,mid,high]=colors[pal].slice(1)
   uni.low.value.set(low);uni.mid.value.set(mid);uni.high.value.set(high)
   if(rebuild){upload(fast.instanceMatrix,count);layout=key}
   upload(height,count)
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
   renderer.render(world,cam)
 }
 function frame(ms){
   if(play){t+=Math.min(.08,(ms-prev)/1000)*1.8;dirty=true}
   if(dirty){evaluate();dirty=false;draw=true}
   if(draw){paint();draw=false}
   prev=ms
   requestAnimationFrame(frame)
 }
 $('#reset').onclick=reset
 reset()
 requestAnimationFrame(frame)
}
init().catch(error=>{$('#error').textContent=error.message;console.error(error)})
