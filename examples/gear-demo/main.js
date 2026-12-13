import * as T from 'three'
import { OrbitControls } from 'three/addons/controls/OrbitControls.js'
import { RoomEnvironment } from 'three/addons/environments/RoomEnvironment.js'
const $ = selector => document.querySelector(selector)
const tau = 2 * Math.PI
const specs = [
  ['歯数', 18, 80, 1, 24, ''],
  ['モジュール', .5, 4, .1, 2, ' mm'],
  ['圧力角', 20, 30, 1, 20, '°'],
  ['厚み', 2, 16, .2, 6, ' mm'],
  ['軸穴径 / 歯底径', 10, 75, 1, 35, '%'],
  ['面取り', 0, .7, .05, .3, ' mm'],
]
function makeGear(teeth, module, pressure, thickness, borePercent, bevel) {
  const pitch = module * teeth / 2
  const base = pitch * Math.cos(pressure * Math.PI / 180)
  const root = pitch - 1.25 * module
  const tip = pitch + module
  const bore = root * borePercent / 100
  const involute = t => t - Math.atan(t)
  const parameter = radius => Math.sqrt(Math.max(0, (radius / base) ** 2 - 1))
  const halfAngle = radius => Math.PI / (2 * teeth) + involute(parameter(pitch)) - involute(parameter(radius))
  const start = Math.max(root, base)
  const outline = []
  const add = (angle,radius) => outline.push([angle,radius])
  for (let tooth=0;tooth<teeth;tooth++) {
    const center = tooth * tau / teeth
    const flank = (side, index) => {
      const radius = start + (tip-start)*index/8
      add(center + side*halfAngle(radius),radius)
    }
    add(center-Math.PI/teeth,root)
    if (start>root) add(center-halfAngle(start)-.08/teeth,root)
    for(let i=0;i<=8;i++) flank(-1,i)
    for(let i=1;i<4;i++) add(center+halfAngle(tip)*(i/2-1),tip)
    for(let i=8;i>=0;i--) flank(1,i)
    if (start>root) add(center+halfAngle(start)+.08/teeth,root)
  }
  const chamfer=Math.min(bevel,module*.22,thickness*.2)
  const top=thickness/2
  const rings=[
    [r=>r,-top+chamfer],[r=>r,top-chamfer],
    [r=>r-chamfer,top],[()=>bore+chamfer,top],
    [()=>bore,top-chamfer],[()=>bore,-top+chamfer],
    [()=>bore+chamfer,-top],[r=>r-chamfer,-top],
  ]
  const point=(ring,index)=>{
    const [a,r]=outline[index]
    const [radius,y]=rings[ring]
    return [radius(r)*Math.cos(a),y,radius(r)*Math.sin(a)]
  }
  const positions=[], indices=[]
  // Separate shading bands keep the cap normals axial and the side normals smooth.
  for(let ring=0;ring<rings.length;ring++){
    if (!chamfer && [1,3,5,7].includes(ring)) continue
    const first=positions.length/3, next=(ring+1)%rings.length, n=outline.length
    for(let i=0;i<n;i++) positions.push(...point(ring,i),...point(next,i))
    for(let i=0;i<n;i++){
      const a=first+i*2,b=first+((i+1)%n)*2
      indices.push(a,a+1,b,b,a+1,b+1)
    }
  }
  const geometry=new T.BufferGeometry()
  geometry.setAttribute('position',new T.Float32BufferAttribute(positions,3))
  geometry.setIndex(indices)
  geometry.computeVertexNormals()
  geometry.scale(1/tip,1/tip,1/tip)
  return {geometry, diameter:tip*2, bore:bore*2, chamfer, offset:top/tip}
}

try {
  const canvas=$('canvas')
  const renderer=new T.WebGLRenderer({canvas,antialias:true})
  renderer.setPixelRatio(Math.min(devicePixelRatio,1.75))
  renderer.toneMapping=T.ACESFilmicToneMapping
  renderer.shadowMap.enabled=true
  renderer.shadowMap.type=T.PCFSoftShadowMap
  const scene=new T.Scene()
  scene.background=new T.Color(0xe8e5dd)
  const pmrem=new T.PMREMGenerator(renderer), room=new RoomEnvironment()
  scene.environment=pmrem.fromScene(room,.04).texture
  room.dispose();pmrem.dispose()
  const lamp=new T.DirectionalLight(0xffedda,3)
  lamp.position.set(-2,4,2);lamp.castShadow=true
  lamp.shadow.mapSize.set(1024,1024);lamp.shadow.normalBias=.005
  Object.assign(lamp.shadow.camera,{left:-2,right:2,bottom:-2,top:2})
  scene.add(lamp)
  const floor=new T.Mesh(new T.PlaneGeometry(200,200),new T.MeshStandardMaterial({color:0xd9d4c9,roughness:.85}))
  floor.rotation.x=-Math.PI/2;floor.receiveShadow=true;scene.add(floor)
  const gear=new T.Mesh(new T.BufferGeometry(),new T.MeshStandardMaterial({color:0xdca75d,metalness:.84,roughness:.28}))
  gear.castShadow=true;gear.receiveShadow=true;scene.add(gear)
  const camera=new T.PerspectiveCamera(33,1,.02,100)
  const controls=new OrbitControls(camera,canvas)
  controls.minDistance=2;controls.maxDistance=12;controls.maxPolarAngle=1.49
  canvas.style.touchAction='none'
  let dirty=true,update=true,spinning=false,previous=0
  const inputs=specs.map(([name,min,max,step,start,unit])=>{
    const label=document.createElement('label')
    label.innerHTML=name+'<output></output><input type="range">'
    const input=label.querySelector('input'),value=label.querySelector('output')
    Object.assign(input,{min,max,step,value:start})
    input.oninput=()=>{
      value.textContent=input.value+unit
      input.style.setProperty('--p',((input.value-min)/(max-min)*100)+'%')
      update=true
    }
    input.oninput();$('#params').append(label);return input
  })
  function view(top=false){
    camera.position.set(...(top?[0,4.5,.001]:[2.25,3.15,2.75]))
    controls.target.set(0,0,0);controls.update();dirty=true
  }
  $('#top').onclick=()=>view(true);$('#home').onclick=()=>view()
  $('#spin').onclick=()=>{spinning=!spinning;$('#spin').textContent=spinning?'停止':'回転'}
  const finishes=[...document.querySelectorAll('section button')]
  finishes.forEach((button,index)=>button.onclick=()=>{
    gear.material.color.set(index?0xadb9c8:0xdca75d)
    finishes.forEach(b=>b.classList.toggle('on',button===b));dirty=true
  })
  $('#reset').onclick=()=>{
    inputs.forEach((input,index)=>{input.value=specs[index][4];input.oninput()})
    finishes[0].click();gear.rotation.y=0;if(spinning)$('#spin').click();view()
  }
  new ResizeObserver(()=>{
    const w=canvas.clientWidth,h=canvas.clientHeight
    if(!w||!h)return
    camera.aspect=w/h;camera.updateProjectionMatrix();renderer.setSize(w,h,false);dirty=true
  }).observe(canvas)
  controls.addEventListener('change',()=>dirty=true)
  view()
  function frame(time){
    if(update){
      const result=makeGear(...inputs.map(input=>Number(input.value)))
      gear.geometry.dispose();gear.geometry=result.geometry
      floor.position.y=-result.offset-.012
      $('#dimensions').textContent='外径 '+result.diameter.toFixed(1)+' mm　/　軸穴径 '+result.bore.toFixed(1)+' mm'
      update=false;dirty=true
    }
    if(spinning){gear.rotation.y+=Math.min(time-previous,50)*.0006;dirty=true}
    if(dirty){renderer.render(scene,camera);dirty=false;$('#msg').textContent=''}
    previous=time;requestAnimationFrame(frame)
  }
  requestAnimationFrame(frame)
} catch(error) {
  $('#msg').textContent='WebGL 2で描画を開始できませんでした。'
  console.error(error)
}
