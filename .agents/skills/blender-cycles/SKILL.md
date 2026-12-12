---
name: blender-cycles
description: 3D Scene as Code の .scene から Blender Cycles でフォトリアルな静止画と編集用 .blend を作るときに使う。環境診断、汎用GLB変換、クラシック螺旋階段のウォールナット仕上げ、試し描きと本番出力に対応する。
---

# Blender Cycles で静止画を作る

リポジトリ直下から実行する。シーンの正本は .scene に保つ。
形状の変更は原則として .scene に反映し、表示用の演出は区別して報告する。
レンダリングは任意の外部工程。通常のシーン評価に Blender を要求しない。

## 準備

Debian 13、Blender 4.3.2、LLVM 19、Python 3.12 で確認した。
CPU で実行できる。GUI、GPU、外部テクスチャ、pip の bpy は不要。
既存の環境を確認し、不足時だけ導入する。Debian 13 の導入例は次の通り。

```sh
sudo apt-get update
sudo apt-get install blender clang-19 llvm-19 build-essential python3 python3-numpy python3-pil
```

Python が仮想環境ならその環境にも numpy と Pillow を入れる。
Blender 内部の Python は別に bpy と numpy を使用する。

```sh
SKILL_DIR="$PWD/.agents/skills/blender-cycles"
export LLVM_BIN="${LLVM_BIN:-/usr/lib/llvm-19/bin}"
for tool in clang llvm-link opt llc; do "$LLVM_BIN/$tool" --version | head -1; done
python3 -c 'import numpy, PIL'
blender -b --factory-startup --python-exit-code 1 --python-expr 'import bpy,numpy; print(bpy.app.version_string); assert bpy.app.build_options.cycles'
mkdir -p build
python3 dcc.py run examples/slat_gap.scene
```

失敗したら工程を止め、最初のエラーを確認する。assert FAIL があれば描画前に解消する。
出力先に残すべき同名ファイルがあれば先に別名を使うか、新しい作業ツリーを使う。

## 通常の .scene

まず評価結果を GLB に書き出す。カメラは全メッシュの境界から決め、面光源2灯と環境光で照らす。
元の view.camera、view.sun、material.shader の意図は自動再現しない。
手続き材質や個別の演出が必要なら、用途に合わせて変換スクリプトを別途用意する。

```sh
python3 tools/export_gltf.py examples/slat_gap.scene -o build/model.glb
SIZE=25 SAMPLES=2 blender -b --factory-startup -t 2 --python-exit-code 1 \
  -P "$SKILL_DIR/scripts/studio.py" -- build/model.glb build/proof
```

build/proof.png を開いて向き、欠け、露出、材質を点検する。
本番は同じコマンドで SIZE=100 SAMPLES=48、末尾を build/final に変更する。
1200×900 の build/final.png と build/final.blend ができる。

## classic_spiral_stairs 専用の再現手順

```sh
SIZE=25 SAMPLES=2 python3 "$SKILL_DIR/scripts/stair_photo.py"
```

build/walnut.png を確認したら次を実行する。試し描きのファイルを更新する。

```sh
SIZE=100 SAMPLES=48 python3 "$SKILL_DIR/scripts/stair_photo.py"
```

評価済みの三角形を build/stairs.npz 経由で渡し、840×1120 の build/walnut.png と
build/walnut.blend を生成する。色から部材を推定し、木目、真鍮、金属、面取りを設定する。
元の床を市松模様の床に置き換え、壁・窓枠・照明も追加する。寸法と色の前提があるため他のシーンに流用しない。
元の .scene に含まれない演出を明記する。

## 障害対応と確認

- LLVM 19 で floating point constant invalid for type が出た場合だけ、
  v1.44 の小数出力を .9g から .17g にする同梱パッチを試せる。
  下記はコミット済みの HEAD を使う。未コミットの入力は引き継がれない。
  作業ツリーを移ったらその中で上記の描画を再実行する。元のコンパイラは変更しない。

```sh
work=$(mktemp -d)
git worktree add --detach "$work/render" HEAD &&
cd "$work/render" &&
git apply --check "$SKILL_DIR/assets/llvm19.patch" &&
git apply "$SKILL_DIR/assets/llvm19.patch"
```

- OpenImageDenoise 非搭載ビルドに合わせ両スクリプトでデノイズを無効にしている。
  ノイズが強ければ SAMPLES を増やす。SIZE は出力寸法の百分率。
- Blender が正常終了し、今回生成した PNG を目視でき、.blend を開き直せることを確認する。
  下記のパスは成果物に合わせる。出力ファイル、実際の設定、追加演出、未検証事項を報告する。

```sh
blender -b --disable-autoexec build/final.blend --python-exit-code 1 --python-expr 'import bpy; assert bpy.context.scene.camera'
```
