# 常駐WebGPUプレビュー

通常の .scene 実行環境に加え、Python の numpy、Pillow、wgpu==0.29.0 と
WebGPU対応ドライバが必要。リポジトリ直下から実行する。

```sh
python3 -m pip install numpy Pillow wgpu==0.29.0
python3 tools/check_preview_gpu.py
python3 tools/preview_gpu.py examples/classic_spiral_stairs.scene --fit --width 512 --height 448 --azimuth 38 128 218 308 -o build/views
```

既定では利用可能なアダプタを自動選択。Vulkan指定は環境変数
WGPU_BACKEND_TYPE=Vulkan。実デバイスは views.json の adapter を参照。
view.camera の方位・仰角・注視点・画角・距離を読み、--azimuth と
--elevation は度単位で上書き。--fit は注視点を中心とする球で距離を決める。
各視点でカメラの行列のみ更新し、単一の描画パスから4枚を読み戻す。
draw_read_ms は行列更新から読み戻しまで。PNG/NPZ保存時間は含まない。

## 常駐モード

```sh
python3 tools/preview_gpu.py examples/classic_spiral_stairs.scene --stdin --fit -o build/live
```

標準入力に1行1リクエスト。応答は標準出力にJSON、ログは標準エラー。
EOFで終了。各行を job-0000 から順に保存し、同じ出力先で再起動すると上書きする。

```json
{"azimuth":[0,90,180,270],"elevation":20}
{"azimuth":[45]}
{"reload":true,"time":0.5,"param":[]}
```

カメラ変更だけならシーンを再評価しない。reload、time、param のいずれかを
指定するとソースを再評価し、未指定の時刻とパラメータには起動時の値を使う。
param は --param と同じ name=value 文字列の配列。材質指定が同じなら
パイプラインも再利用する。Pythonでは Preview.load(text) に評価済みの
標準出力を渡し、draw(azimuth, elevation) で保存せず配列を取得できる。
使用後は dev.destroy() を呼ぶ。

## 出力

各番号フォルダに確認用PNGと maps.npz。配列は左上原点、行・列順。

- rgba は透明背景の8ビットsRGB。ブラウザ版と tools/wasm/preview.wgsl を共有。
  view.sun の方向、material.shader の木目と石材、発光を使用。
- normal はカメラ側に向けたワールド空間の単位法線（float16）。
- depth は視線軸に沿った正の距離（シーン単位、float32）。PNGは視点ごとに近いほど明るく正規化。
- part は uint32。背景は全出力で0。部品名は views.json の paths[id] または
  NPZの names[id-1]。面の由来パス、なければ形状名、無名なら連番。
  同名は同じID。パス集合の変化で番号が変わり得るため、異なるシーン間は名前で照合。
  part.png は疑似色。数値検証には必ずNPZを使用。
- mvp は列ベクトルに左から掛ける4×4行列（逆深度）。

対象は不透明なインスタンスとメッシュ。透過はエラー、スプラットは対象外。
ブラウザ側は従来通り単一カラー出力。多視点・数値マップはPython版の機能。
