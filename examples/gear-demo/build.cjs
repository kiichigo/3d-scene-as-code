const fs = require('node:fs');
const esbuild = require('esbuild');
const bundle = esbuild.buildSync({
  entryPoints: ['main.js'], bundle: true, minify: true, write: false,
}).outputFiles[0].text;
const license = fs.readFileSync('node_modules/three/LICENSE', 'utf8');
const template = fs.readFileSync('page.html', 'utf8');
fs.writeFileSync('Gear.html', template.replace('/*BUNDLE*/', () => '/*' + license + '*/\n' + bundle));
