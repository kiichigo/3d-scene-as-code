#!/usr/bin/env python3
"""HTML概要レポート生成（単一HTML、画像埋め込み）。

使い方:
    python3 tools/make_overview.py [出力先]
既定の出力先は ~/workspace/your_files/llvm-dcc-overview.html。
サンプル画像は build/ の生成物を使い、幅880px以下のJPEGに
縮小して埋め込む（GIFはアニメーションのまま埋め込む）。
数値（マイルストーン数・テスト数等）は下の定数を更新すること。
"""
import base64
import html
import io
import pathlib
import sys

from PIL import Image

ROOT = pathlib.Path(__file__).resolve().parent.parent
BUILD = ROOT / "build"

VERSION = "v1.43"
DATE = "2026年12月12日"
MILESTONES = 143
TESTS = 321
BUILTINS = 224
EXPERIMENTS = 15

# (タイトル, 画像ファイル, 説明, シーンプログラム)
SAMPLES = [
    ("椅子（パラメータ付き部品）", "chair_render.png",
     "座面幅・奥行き・座面高・背もたれ高がパラメータの椅子コンパウンドから生成した5脚。自前レンダラによる描画。",
     "examples/chair.scene"),
    ("直線階段（段数がパラメータ）", "stairs_render.png",
     "段数から蹴上げ・踏み面・手すりを導出する階段コンパウンド。最上段の高さが全体高さに一致することをassertで固定。",
     "examples/stairs.scene"),
    ("螺旋階段", "spiral_stairs_render.png",
     "基底行列で段を回しながら積む螺旋階段。接続フレーム（entry/exit）も返す。",
     "examples/spiral_stairs.scene"),
    ("振り子（アニメーション）", "pendulum.gif",
     "時間は scene(t) の明示的入力。同じtからは常に同じ絵が出る。",
     "examples/pendulum.scene"),
    ("二重振り子（シミュレーション）", "double_pendulum.gif",
     "状態遷移をfoldで積分し、チェックポイントキャッシュで再評価を速くする。カオスでも決定的。",
     "examples/double_pendulum.scene"),
    ("ジオメトリ（メッシュ構築）", "geometry_render.png",
     "箱・球・円筒・回転体・押し出し等の生成操作で作るインデックス付きメッシュ値。体積・閉性も問い合わせできる。",
     "examples/geometry.scene"),
    ("IK（逆運動学）", "ik.gif",
     "解析的2ボーンIKとFABRIKチェーン。届かない場合は誤差ポートで返す。",
     "examples/ik.scene"),
    ("6DOF IK（先端姿勢の一致）", "ik6.gif",
     "球面手首の3セグメント腕で先端の位置と向きを同時に合わせる。角度誤差もポートで返す。",
     "examples/ik6.scene"),
    ("クランク機構", "crank.gif",
     "クランク・スライダ機構を閉形式で解く。96フレーム全てで拘束をassert。",
     "examples/crank.scene"),
    ("スキニング＋IK統合（触手）", "tentacle.gif",
     "IKチェーンの関節からボーン行列を作り、テーパー管をスキニングする。体積比もassert。",
     "examples/tentacle.scene"),
    ("部屋と部分差し替え（由来パス）", "override_render.png",
     "部品は room/chairs/chair1/leg のような由来パスを持ち、除去・置換・構造的差分で意図しない変更が無いことを検証できる。",
     "examples/override.scene"),
    ("開口付き壁", "wall_render.png",
     "窓・入口の開口を渡すとセグメント分割を自動計算し、開口フレームを返す壁コンパウンド。",
     "examples/wall.scene"),
    ("色・材質属性", "materials_render.png",
     "要素ごとの線形RGB・不透明度・粗さ。透明合成と粗さ鏡面はレンダラ、USD/glTFにも写像される。",
     "examples/materials.scene"),
    ("発光材質とブルーム", "emissive_bloom.png",
     "発光は線形RGBで1を超えられる。間接光（1バウンス、発光面直接サンプリング＋MIS）とブルームは既定オフのオプトイン。",
     "examples/emissive.scene"),
    ("プロシージャルマテリアル（位置ベース）", "procedural_materials_render.png",
     "決定的なhash/noiseで位置から色を決める。要素の細かさが模様の解像度になり、費用は部品数としてassertできる。",
     "examples/procedural_materials.scene"),
    ("布シミュレーション", "cloth.gif",
     "格子質点＋距離拘束のVerlet積分。摩擦・曲げ・自己衝突・風・連続衝突判定まで入っている。",
     "examples/cloth.scene"),
    ("布の折り畳み（自己衝突）", "cloth_fold.gif",
     "厚みパラメータで自己衝突を分離し、二層スタックに静定する。",
     "examples/cloth_fold.scene"),
    ("布の風", "cloth_wind.gif",
     "定常風＋突風モデル。軌跡はtの純粋関数のまま、チェックポイント再開もビット一致。",
     "examples/cloth_wind.scene"),
    ("Catmull-Rom軌跡", "catmull_path.gif",
     "キーフレーム補間は線形／smoothstep／Catmull-Rom。行列キーはTRS分解＋slerp。",
     "examples/catmull_path.scene"),
    ("クォータニオン・モーション補完", "quat_motion.gif",
     "単位クォータニオン型でlog/exp・slerpが著者側に公開され、squad補間がシーンコードで書ける。角速度の跳びはslerp比で約1/40。",
     "examples/quat_motion.scene"),
    ("フラクタルの木（反復展開）", "fractal_tree_render.png",
     "再帰は無く、foldでフロンティアを展開する。深さ10で2,047部品。",
     "examples/fractal_tree.scene"),
    ("シェルピンスキーとMengerスポンジ", "fractal_sierpinski_render.png",
     "MengerスポンジはfieldのCSG反復。field評価の加速でdepth3抽出が約15倍速くなった。",
     "examples/fractal_sierpinski.scene"),
    ("マンデルバルブ", "mandelbulb_render.png",
     "脱出時間反復の距離推定を返すパラメータ化プリミティブ。勾配は反復への自動微分。",
     "examples/mandelbulb.scene"),
    ("fieldのドメイン変形", "field_warp_render.png",
     "ねじり・曲げ・ミラー。符号は厳密で、距離の歪みは勾配の長さに出る。",
     "examples/field_warp.scene"),
    ("fieldの適応的抽出", "field_adaptive_render.png",
     "表面近傍だけ八分木で細分化する整合四面体マーチング。滑らかな表面では面数が1桁落ちる。",
     "examples/field_adaptive.scene"),
    ("カフェ店内（記述しやすさの実験3）", "exp_d_cafe_render.png",
     "仕様書とライブラリだけを渡したエージェントの新規制作。262部品、assert23件、干渉0。",
     "experiments/exp_d_cafe.scene"),
    ("カフェ改修（実験5）", "exp_f_cafe2_render.png",
     "壁・ガラス・材質・注釈の新機能で作り直し、修正0回で完成。実験3の摩擦が消えたことを確認。",
     "experiments/exp_f_cafe2.scene"),
    ("ベーカリー（実験4：並行制作）", "exp_e_bakery_render.png",
     "2エージェントが盲検で並行制作し無編集で統合。名前衝突なし、規約も独立に一致。",
     "experiments/exp_e_bakery.scene"),
    ("日本庭園（実験6：未踏ドメイン）", "exp_g_garden_render.png",
     "石灯籠・飛び石・池・橋・植栽。361部品、assert28件全合格。",
     "experiments/exp_g_garden.scene"),
    ("機械式時計", "watch.gif",
     "テンプ2Hz・毎秒4拍でガンギ車が半歯ずつ進み、輪列を逆向きに辿って針の角度を決める。歯数比・噛み合い位相・周期をassertで固定。",
     "examples/watch.scene"),
    ("リアルな造形の部屋", "realistic_room_gi32.png",
     "家具ライブラリと造形部品主体の1室。間接光（1バウンス）付きレンダ。",
     "examples/realistic_room.scene"),
    ("書斎の一角（実験7）", "exp_h_study_render.png",
     "仕様書とライブラリだけを渡したエージェントの新規制作。assert29件全合格、干渉cross 0。",
     "experiments/exp_h_study.scene"),
    ("机セット（家具ライブラリ）", "desk_set_render.png",
     "机・デスクチェア・デスクランプ・本棚。配置フレームで椅子を机に向けて置く。",
     "examples/desk_set.scene"),
    ("玄関＋ダイニング（実験8：並行制作2）", "exp_i_entry_dining_render.png",
     "geometry由来パス込みの並行制作を無編集統合。コンパイル失敗は両担当とも0回。",
     "experiments/exp_i_entry_dining.scene"),
    ("プロトタイプ束縛のダイニング", "prototype_dining_render.png",
     "箱部品の椅子・机に形状名→geometryの束縛表を適用すると造形が変わる。束縛は値で、場面ごとに別の表を使える。",
     "examples/prototype_dining.scene"),
    ("子供部屋（実験9）", "exp_j_kids_room_render.png",
     "箱部品＋プロトタイプ束縛13形状で造形。assert50件全合格。",
     "experiments/exp_j_kids_room.scene"),
    ("椅子24脚（共有表現出口）", "instanced_chairs_render.png",
     "instanced文で共有メッシュ＋要素ノードとして出す。GLBはベイク版の約1/24。",
     "examples/instanced_chairs.scene"),
    ("図書館の書架列（実験10）", "exp_k_library_render.png",
     "本1,069冊を含む要素1,601個。共有表現でglTFはベイク版の約1/7.5、材質はパレット量子化で269→111個。",
     "experiments/exp_k_library.scene"),
    ("本の部分塗り", "book_paint_render.png",
     "要素材質をプロトタイプ内部パスの範囲にだけ適用し、表紙色だけ変えてページ・帯は固定する。",
     "examples/book_paint.scene"),
    ("岩場の洞窟入口と結晶の祠（実験11）", "exp_l_cave_shrine_render.png",
     "field主体の新規制作。硬いCSG・smooth合成・ドメイン変形・勾配配置・適応抽出をすべて使用。assert36件全合格、コンパイル失敗0回。",
     "experiments/exp_l_cave_shrine.scene"),
    ("からくり人形（実験12）", "exp_m_karakuri.gif",
     "12秒周期でお茶を運ぶからくり。キーフレーム＋歯車機構＋IK＋クォータニオンで、お盆の水平を腕のIKが吸収する。49フレーム×assert36件が全合格。",
     "experiments/exp_m_karakuri.scene"),
    ("街角（実験13：屋外）", "exp_n_street_corner_render.png",
     "交差点・カフェ・オフィス・植栽・街灯の屋外ジオラマ。推奨カメラと夕方の日照はview noteでシーン側に宣言し、フラグ無しでこの絵が出る。花壇の花はレイキャストで土と葉の表面に着座させ、隙間assertで固定。",
     "experiments/exp_n_street_corner.scene"),
    ("レイキャスト配置", "raycast_placement_render.png",
     "真下レイで表面を測って部品の底を合わせる配置定型。法線に沿わせる形もあり、配置失敗はhit=falseというデータになってassertで捕まる。座標の推測を実測に置き換える。",
     "examples/raycast_placement.scene"),
    ("数値探索：家具配置", "search_room_render.png",
     "読み椅子1脚の位置・向きを、干渉なし・通路クリアランス・希望位置への近さで探索。3,848評価を約1秒（バッチ評価）、LLMの座標の試行錯誤は0回。結果と探索条件をコードに焼き込む。",
     "examples/search_room.scene"),
    ("数値探索：四節リンク機構（実験14）", "exp_o_linkage_search.gif",
     "リンク長4パラメータを探索してカップラ点のD字軌道を目標直線に寄せる。誤差は初期値の約1/31。制作担当は探索宣言を書くだけで、リンク長の試行錯誤は0回。",
     "experiments/exp_o_linkage_search.scene"),
    ("数値探索：布パラメータ", "search_cloth.gif",
     "風を受けるカーテンの剛性・減衰・曲げ等5次元を目標形状との差で探索。569評価、誤差は推測値の約1/6。費用は計画上限×1評価費用で事前に読める。",
     "examples/search_cloth.scene"),
    ("シルエット比較：急須の近似", "silhouette_search_sheet.png",
     "参照急須の輪郭IoUを評価関数に、パラメトリック急須6つまみを探索。IoU 0.629→0.951。残差は蓋と注ぎ口下側に読める形で残り、候補族の不足が数値と画像で報告される。",
     "examples/search_silhouette.scene"),
    ("深度・法線の診断比較", "search_surface_maps.png",
     "正面シルエットがIoU 1のまま、内側の膨らみを深度・法線の差だけで探索して参照パラメータをほぼ復元。左が初期推測の深度差、中が焼き込み後、右が法線マップ。",
     "examples/search_surface.scene"),
    ("Bezier断面の花瓶", "search_bezier_render.png",
     "少数の制御点で書けるBezier断面曲線を回転体へ標本化し、制御点6つまみをシルエット探索。IoU 0.700→0.996。形は復元したが制御点は参照と一致しないことも記録した。",
     "examples/search_bezier.scene"),
    ("曲率・連続性の診断（ゼブラ）", "curvature_vase_zebra.png",
     "由来パス群ごとに二面角・曲率・曲率変動を測り、滑らかさ意図／意図的な角をnoteで宣言して判定する。ゼブラの縞は胴で流れ、唇の折れ（赤）で途切れる。",
     "examples/curvature_vase.scene"),
    ("石灯籠（実験15：参照形状からのモデリング）", "exp_p_lantern_render.png",
     "画像のみ開示の参照形状を、シルエット・深度・法線の計測と数値探索で再現。平均IoU 0.894→0.972、探索4段7,450評価。曲率診断の意図11件も合格。",
     "experiments/exp_p_lantern.scene"),
    ("クラシックな螺旋階段", "classic_spiral_stairs_gi.png",
     "揃った機能を馴染みのある対象に向けたショーケース。扇形踏み板の生成時木目、螺旋を近似するBezierチェーン掃引の流線型手すり、旋盤プロファイルの手すり子、入口のボリュート、石の市松床。22,508面、間接光付きレンダ。",
     "examples/classic_spiral_stairs.scene"),
]


def image_data_uri(name):
    path = BUILD / name
    if name.endswith(".gif"):
        return "data:image/gif;base64," + base64.b64encode(path.read_bytes()).decode()
    img = Image.open(path).convert("RGB")
    if img.width > 880:
        img = img.resize((880, round(img.height * 880 / img.width)), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=82)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()


def code_excerpt(rel, lines=30):
    text = (ROOT / rel).read_text().splitlines()
    head = "\n".join(text[:lines])
    if len(text) > lines:
        head += "\n  // ..."
    return html.escape(head)


def sample_html(title, image, caption, scene):
    return f"""<h3>{html.escape(title)}</h3>
<figure>
  <img src="{image_data_uri(image)}" alt="{html.escape(title)}">
  <figcaption>{html.escape(caption)}</figcaption>
</figure>
<pre><code>{code_excerpt(scene)}</code></pre>
"""


def main():
    out = pathlib.Path(sys.argv[1]) if len(sys.argv) > 1 else \
        pathlib.Path.home() / "workspace/your_files/llvm-dcc-overview.html"
    samples = "\n".join(sample_html(*s) for s in SAMPLES)
    doc = f"""<!DOCTYPE html>
<html lang="ja">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>LLMが著者になれるDCC的なもの — 試作の設計思想と現状</title>
<style>
  body {{ font-family: -apple-system, "Hiragino Sans", "Noto Sans JP", sans-serif;
         max-width: 760px; margin: 0 auto; padding: 32px 20px 64px;
         line-height: 1.85; color: #1c1e21; background: #fdfdfc; }}
  h1 {{ font-size: 1.55rem; line-height: 1.4; margin-bottom: 0.2em; }}
  h2 {{ font-size: 1.15rem; margin-top: 2.2em; border-bottom: 2px solid #e3e0d8; padding-bottom: 0.3em; }}
  h3 {{ font-size: 1.02rem; margin-top: 1.8em; }}
  .sub {{ color: #666; font-size: 0.9rem; margin-bottom: 2em; }}
  .lead {{ font-size: 1.05rem; background: #f4f1ea; border-radius: 8px; padding: 16px 20px; }}
  code {{ font-family: ui-monospace, "SF Mono", Menlo, monospace; font-size: 0.92em;
          background: #f0eee8; padding: 0.1em 0.35em; border-radius: 4px; }}
  pre {{ background: #23262b; color: #e8e6e1; border-radius: 8px; padding: 16px 18px;
         overflow-x: auto; font-size: 0.82rem; line-height: 1.6; }}
  pre code {{ background: none; padding: 0; color: inherit; }}
  figure {{ margin: 1.2em 0; }}
  figure img {{ width: 100%; border-radius: 8px; display: block; }}
  figcaption {{ color: #555; font-size: 0.88rem; margin-top: 0.5em; line-height: 1.6; }}
  ul {{ padding-left: 1.4em; }}
  li {{ margin: 0.35em 0; }}
  table {{ border-collapse: collapse; width: 100%; font-size: 0.92rem; }}
  th, td {{ border: 1px solid #ddd8cc; padding: 8px 10px; text-align: left; vertical-align: top; }}
  th {{ background: #f4f1ea; white-space: nowrap; }}
  .note {{ color: #555; font-size: 0.9rem; }}
</style>
</head>
<body>

<h1>LLMが著者になれるDCC的なもの</h1>
<div class="sub">試作（llvm-dcc）の設計思想と現状 — {DATE}時点（{VERSION}）<br>著者：Muse</div>

<div class="lead">
型付きポートを持つコンパウンドの配線と、その本体であるコードをテキストで書き、
全体をLLVMで最適化コンパイルして評価する、プロシージャルなシーン構築の試作。
成果物は絵ではなく、再現性と編集可能性のある<strong>シーンプログラム</strong>である。
</div>

<h2>背景：なぜ作るのか</h2>
<p>
AIによる画像・動画生成の成果物はピクセルであり、確率的で一回性が高い。
同じ指示でも同じ絵は出ず、「この部分だけ直して他はそのまま」という編集が構造的にはできない。
</p>
<p>
一方、従来のDCC（Maya、Houdiniなど）は再現性のあるシーン構築ができるが、
その表現形式は人間が画面で操作するためのもので、LLMには扱いにくい。
ノードグラフをテキストに落とすと、名前参照を辿って配線を頭の中で復元する
「ポインタ追跡」になり、関係するもの同士がテキスト上で遠く離れてしまう。
</p>
<p>
この試作は、LLMが著者として書ける形で、再現性のあるシーン構築を目指すものである。
生成モデルを否定するものではなく、重心をピクセルではなくシーンに置く、というアプローチの違いである。
</p>

<h2>設計思想</h2>
<ul>
  <li><strong>テキストが正、グラフはビュー。</strong>保存・差分・マージはテキストの道具で回る。</li>
  <li><strong>2階層の構造。</strong>上位は型付きポートを持つコンパウンドの粗い配線（ネットリストもテキスト）、
      コンパウンド本体は式と手続きのコード。見た目はC風、核は関数型（純粋関数、値セマンティクス、反復はcollect/foldの2形）。</li>
  <li><strong>全体をLLVMで最適化コンパイル。</strong>コンパウンドは関数、配線は呼び出し列として1モジュールに落とし、
      インライン化で境界のコストを消す。ランタイムCもLTOで一緒に最適化され、境界はそこまで溶ける。</li>
  <li><strong>集合を値として返す。</strong>コンパウンドは副作用で部品を置かず、部品集合を値として返す。
      純粋さを保ったまま部品の階層合成ができる。</li>
  <li><strong>複数の表現が並行する。</strong>instances（部品配置）、splats（ガウシアン）、geometry（メッシュ）、
      field（SDF）が同じ合成の型を共有し、相互変換でつながる。形状名→geometryの束縛表（prototypes）も値で、
      箱部品の集合に別の表を適用すれば造形が変わる。</li>
  <li><strong>決定的評価と検証ループ。</strong>同じ入力からは同じ出力。結果は機械可読な数値で出て、
      ラベル付きアサーションと問い合わせ（bounds、フィルタ、個数、干渉、材質カバレッジ、メッシュ間距離）で検証できる。
      自前libm化によりWasm評価とも全実例で出力がバイト一致する。</li>
  <li><strong>時間と状態も明示的。</strong>アニメーションは <code>scene(t)</code> の明示的入力、
      シミュレーションは状態遷移のfold＋チェックポイントキャッシュ、キーフレーム補間（線形／smoothstep／Catmull-Rom）も組み込み。
      単位クォータニオン型でlog/exp補間も著者が書ける。</li>
  <li><strong>由来パスと部分差し替え。</strong>部品は room/chairs/chair1/leg のような由来パスを持ち（geometryは面グループ単位）、
      除去・置換・構造的差分で「意図しない変更が入っていないか」を機械的に検証できる。意味的注釈（note）で制作意図も残せる。</li>
  <li><strong>名目型で誤配線を止める。</strong>shape（形状名）／path（由来パス）／frame（剛体接続フレーム）／quat（単位クォータニオン）は
      文字列型や生の数値ではなく専用型で、構築経路が不変条件を保証する。出力に現れる名前はソースをgrepすれば全て見つかる。</li>
  <li><strong>出口はベイクと共有の2形。</strong>数値出力が正で、USD（Maya/UE）・glTF（UE/Unity）・OBJ・PLYへベイクして持ち出す。
      大量反復は共有メッシュ＋要素ノードの共有表現でも出せる。テクスチャベイク、コリジョン写像も用意。
      Wasmモジュール化してブラウザでパラメータをいじりながら評価もできる（WebGPUプレビュー）。</li>
  <li><strong>計測と数値探索で試行錯誤を置き換える。</strong>レイキャストで表面までの距離・法線・由来パスを実測し、
      配置は推測座標ではなく表面への着座で書く。LLMの試行錯誤のうち数値的に解ける部分は制作時探索に任せ、
      探索対象・制約・評価関数を指定して解を求め、結果と条件をnote/assertでコードに焼き込む（家具配置・機構・カメラ構図・布・形状近似で実証）。
      シルエットIoU・深度・法線・曲率の診断も同じ評価関数の枠に乗る。</li>
  <li><strong>時間も機械可読に報告する。</strong>コンパイル・評価・レンダ・探索の各道具が実行時間を返し、予算超過は警告になる。
      LLMは待ち時間にイライラしない分、異常な時間経過を繰り返す前に気がつけることが要る。</li>
  <li><strong>制作課題駆動の開発。</strong>具体的な制作課題を与え、困難を分類し、道具を改良する循環で育てる。
      評価軸は「何が作れるか」だけでなく「作ることがどれだけ容易になったか」。
      仕様書とライブラリだけを渡す記述しやすさの実験を{EXPERIMENTS}件実施した。</li>
</ul>

<h2>現状の実装段階</h2>
<table>
  <tr><th>段階</th><td>{VERSION}（2026年12月10日夜に着手し、検証と改善のループを回して育成中。マイルストーン{MILESTONES}件）。
      コンパイラ約6,700行、ツール約11,600行、ランタイムC約11,700行、シーンプログラム139ファイル約23,700行。
      バージョン履歴はGitに残し、マイルストーンごとにタグ付け。</td></tr>
  <tr><th>型</th><td><code>f32</code> / <code>i32</code> / <code>bool</code> / <code>vec3</code> / <code>mat4</code> / <code>frame</code> /
      <code>quat</code> / <code>instances</code> / <code>splats</code> / <code>geometry</code> / <code>field</code> /
      <code>shape</code> / <code>path</code> / <code>prototypes</code> / 配列</td></tr>
  <tr><th>言語機能</th><td>コンパウンド定義（型付き入出力ポート、名前付き引数・return、require前提条件）、式・let束縛（同型の逐次再束縛可）・if式・ブロック式、
      <code>collect</code>、<code>fold</code>、分解束縛、import、循環検出、シーン引数宣言（型・既定値・範囲付き）。組み込み{BUILTINS}本</td></tr>
  <tr><th>コンパイル</th><td>PythonフロントエンドがLLVM IRテキストを生成し、ランタイムCのビットコードとリンクして全体最適化（LTO）→ llc。
      コンパウンド境界が最適化で消えることをテストで毎回検証。通常シーンの実行は数ms、布評価はLTOで約3.4倍速。
      同じIRからwasm32モジュール（数十KB）も生成でき、ブラウザプレイグラウンド（単一HTML、WebGPU描画）で評価できる</td></tr>
  <tr><th>検証</th><td>言語テスト{TESTS}ケース＋ツール検証群23本（エクスポータ／プレビュー／レンダラ／差分／干渉／キャッシュ／Wasm／プレイグラウンド／LTO／field加速／探索／シルエット／曲率／時間報告）。
      著者向け仕様書（SPEC.md）と記述しやすさの実験{EXPERIMENTS}件（本棚・部分修正・カフェ・並行制作・カフェ改修・日本庭園・書斎・並行制作2・子供部屋・図書館・洞窟の祠・からくり・街角・リンク機構探索・石灯籠の参照モデリング）</td></tr>
  <tr><th>出口</th><td>USD（USDA、Mesh／timeSamples／材質／コリジョン／共有参照対応、本物のUSD実装で実検証済み）、glTF/GLB、OBJ、PLY（3DGS形式）。
      テクスチャベイクはGLBとUSDAの2出口。自前レンダラ（影、透明・発光、間接光、ブルーム、ベイクGLB直接描画）と等角投影プレビュー。
      将来候補：Maya/UE/Unityプラグイン方式（Houdini Engine式）</td></tr>
  <tr><th>制作支援</th><td>レイキャスト配置、数値探索（グリッド／ラテン超方格標本＋多点開始、バッチ評価、費用見積もりと時間報告）、
      シルエット・深度・法線・曲率の診断比較、view note（推奨カメラ・日照・空）とmaterial.shader note（木・石パターンの宣言）</td></tr>
  <tr><th>まだ無いもの</th><td>正式名称、一般のUV展開（アトラス）、構造化出力、ブーリアン演算（メッシュCSG）、GUI、
      名前付き座標空間・単位型、写真入力からの輪郭抽出・カメラ推定、実エディタ取り込み検証</td></tr>
</table>

<h2>試作シーンと言語の例</h2>
<p>各サンプルについて、プレビューと実際のシーンプログラム（抜粋）を示す。部品はライブラリファイルからimportして再利用する。</p>

{samples}

<p class="note">画像は数値出力を描いた検証用表示（自前レンダラ／プレビュー）であり、数値出力が正である。</p>

<h2>位置づけと今後</h2>
<p>
コアの思想（型付きデータフロー、ポート付きコンパウンド、値セマンティクス、全体コンパイル）は
MayaのBifrost/Aminoに近い。違うのは著者の形で、Bifrostはグラフが正で中身も最後までグラフなのに対し、
こちらはテキストが正で中身はコードである。Houdiniの「シーンはレシピ」という思想とも通じる。
</p>
<p>
制作課題駆動のループで、階段・アニメーション・USD・スプラッティング・シミュレーション・ジオメトリ・SDF・IK・
レンダラ・接続座標系・干渉チェック・由来パス・構造的差分・配列・キーフレーム・スキニング・材質・注釈・
布・フラクタル・プロシージャルマテリアル・Wasm・プレイグラウンド・LTO・間接光・テクスチャベイク・
field加速と適応抽出・プロトタイプ束縛と共有表現・クォータニオン・レイキャスト・数値探索・時間報告・
シルエット／深度／法線／曲率の診断・Bezier断面まで進んだ。進歩の経緯は別HTML（llvm-dcc-history.html）に時代区分でまとめてある。
次候補は、正式名称、テクスチャ／UVの残り、構造化出力、プラグイン方式、フロントエンド移植など。
実際に書いてみて困った順に進める。
</p>

</body>
</html>
"""
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(doc)
    print(out, len(doc.encode()), "bytes,", len(SAMPLES), "samples")


if __name__ == "__main__":
    main()
