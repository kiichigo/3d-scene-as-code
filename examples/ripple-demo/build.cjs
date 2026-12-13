const fs=require('fs'),read=f=>fs.readFileSync(f,'utf8')
const js=require('esbuild').buildSync({entryPoints:['main.js'],bundle:true,minify:true,write:false}).outputFiles[0].text
fs.writeFileSync('Ripple.html',read('page.html').replace('/*BUNDLE*/',()=> '/*'+read('node_modules/three/LICENSE')+'*/\n'+js.replace('WASM_DATA',fs.readFileSync('ripple.wasm').toString('base64'))))
