# Ripple

WASMで波を評価し、Three.jsで描画する単一HTMLデモ。既定のDモードは行列をWASMから直接読み、配置を再利用して高さだけ更新します。A〜Dの比較計測もできます。

リポジトリ直下でLLVMとWASMビルド用のツールチェーンを設定して実行します。

```sh
mkdir -p build/ripple-demo
PYTHONPATH=tools/wasm python3 -c 'from pathlib import Path; from build_wasm import build_wasm; build_wasm(Path("examples/ripple-demo/ripple.scene"), Path("examples/ripple-demo/ripple.wasm").resolve(), Path("build/ripple-demo").resolve(), direct=True)'
cd examples/ripple-demo
npm ci
node build.cjs
```

生成された `Ripple.html` はWebGL 2対応ブラウザでオフラインでも開けます。計測はGPUの完了待ちを含みません。
