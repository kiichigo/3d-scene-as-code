#!/usr/bin/env python3
"""llvm-dcc 進歩の経緯HTML生成（単一HTML、画像埋め込み、外部参照なし）。

使い方:
    python3 tools/make_history.py [出力先]
既定の出力先は ~/workspace/your_files/llvm-dcc-history.html。
画像は build/ の生成物を使い、幅760px以下のJPEGに縮小して埋め込む
（GIFはアニメーションのまま埋め込む）。
"""
import base64
import html
import io
import pathlib
import sys

from PIL import Image

ROOT = pathlib.Path(__file__).resolve().parent.parent
BUILD = ROOT / "build"

# (版範囲, 題, ヒトの挟み込み, Museの判断・実装, 機能の進歩, [(画像, キャプション)])
ERAS = [
    ("v0.1–v0.2", "起点：シーンプログラムという形",
     "Maya DG・Bifrost・Houdiniを題材に「LLMが使う前提のDCC」を議論。型付きポートのコンパウンド、"
     "中身は式・手続きコード、全体をLLVMで最適化コンパイルして境界コストを消す構想。"
     "成果物は再現・編集可能なシーンプログラム。LLVM IR生成→llc/clang案を採用。",
     "言語の核は関数型に決めた：純粋コンパウンド、値セマンティクス、反復はcollect/fold固定、"
     "再帰・クロージャなし。部品集合そのものを値（instances）にする方式を実験的に採用し、"
     "コンパウンド階層で複雑な形状を作れるようにした。境界消去はテストで固定。",
     "型付きポート、式・let・if、scene、assert、数値出力。椅子13部品×5脚、机→部屋→建物で115部品。",
     [("chair_render.png", "パラメータ付き椅子コンパウンド。最初の絵は箱の集合だった")]),

    ("v0.3–v0.6", "階段と時間",
     "試作の題材に階段、次に「螺旋階段かな」と指定。アニメーションの時間の扱いも議論した。",
     "螺旋階段は基底行列で足りると判断しクォータニオンは入れなかった（補間が要る場面まで保留）。"
     "ファイル間再利用の不足からimportを入れ、時間はscene(t)の明示的入力にした。",
     "パラメトリック階段（段数から寸法導出、最上段=全体高さをassert）、import、--frames評価。",
     [("spiral_stairs_render.png", "螺旋階段。段を回しながら積む"),
      ("pendulum.gif", "振り子波。時間は明示的入力で、同じtからは常に同じ絵")]),

    ("v0.7–v0.14", "問い合わせと、表現の拡張",
     "Gaussian splatting、シミュレーションのΔt定式化、IKと、題材を次々に投げた。",
     "数値で検証できる問い合わせ（bounds・個数・ラベル付きassert）を先に揃えた。"
     "splatsは共分散を内部表現にしてアフィン変換を正確にし、シミュレーションは状態を"
     "コンパウンドの出力ポートとしてfoldで回す形に。チェックポイントキャッシュで再評価を速くした。",
     "USD書き出し、splats型＋PLY、fold＋RK4二重振り子、geometry（メッシュ値）、field（SDF/CSG）、IK。",
     [("double_pendulum.gif", "二重振り子。カオスでも決定的で、キャッシュ有無で出力バイト一致"),
      ("field_mesh.png", "field（SDF）のCSGと抽出。メタボール的な融合ができる")]),

    ("v0.15–v0.35", "見える化と、記述しやすさの実験",
     "レンダラは自前で、という選択。外部レビュー（ChatGPT）も共有され、"
     "「同じLLMがどれだけ楽に作業できるかで評価せよ」という視点が入った（参考程度に、という留保付き）。",
     "自前レンダラ（影・BVH）を実装し、接続フレーム・干渉チェック・名前付き引数・部分差し替え・"
     "由来パス・構造的差分を揃えた。仕様書とライブラリだけを渡す制作実験を始め、"
     "摩擦を分類して次候補化する回し方を確立した。",
     "実験1〜3（本棚・部分修正・カフェ）、配列型、キーフレーム、スキニング、整数型i32、性能計測とcollect高速化。",
     [("exp_d_cafe_render.png", "実験3：仕様書とライブラリだけで作ったカフェ内装（262部品）")]),

    ("v0.36–v0.50", "材質・注記・布",
     "実験の摩擦を材料に、次に何を入れるかの方向付けを続けた。",
     "開口付き壁、要素ごとの材質（色・透明・粗さ）、note（意図の機械可読な記録）、"
     "require（前提条件の明示）を入れた。布は拘束射影（PBD的）を選び、"
     "順序独立性のためJacobi反復にした。glTF書き出しも追加。",
     "Catmull-Rom補間、6DOF IK、並行制作実験、布シミュレーション（摩擦・曲げ）、配列チェックポイント。",
     [("cloth.gif", "布。ピン留めカーテンと球へのドレープ")]),

    ("v0.51–v0.67", "名前の値化、フラクタル、Wasm",
     "フラクタル、プロシージャル材質とリアルタイムシェーダ、Wasmでブラウザ動作、"
     "将来のUEウォークスルーとMaya/UE/Unity出口、Houdini Engine方式のプラグイン——"
     "出口と将来像の挟み込みが多かった（急ぎではない、という留保付き）。",
     "形状名と由来パスを値の型（shape/path）にして誤配線をコンパイルエラーにした。"
     "フラクタルは再帰禁止のままfoldのフロンティア展開で書けることを示した。"
     "Wasm評価はEmscriptenなしのfreestanding構成で実現し、シーンパラメータと"
     "単一HTMLプレイグラウンド、LTOによるランタイム境界溶解まで進めた。",
     "コリジョン写像、布の自己衝突、実験6日本庭園、発光材質、接地定型、frame型、位置ベース材質。",
     [("fractal_tree_render.png", "フラクタルツリー。再帰なし、foldの展開で2,047部品"),
      ("exp_g_garden_render.png", "実験6：日本庭園。石灯籠・飛び石・池・橋")]),

    ("v0.68–v0.80", "時計と、箱っぽさの解消",
     "「ちょっと難しそうな機械式時計のアニメーションなんかどうだろう」、"
     "そして「サンプルがボックス集合っぽすぎるのを徐々にリアルな造形にできていくといい」。",
     "時計はテンプが運動を定義し輪列を逆向きに辿る形で、歯数比・噛み合い位相・周期をassertで固定した。"
     "箱っぽさには丸み付き箱・造形部品・家具ライブラリで応え、間接光・UV/テクスチャベイク・"
     "field加速（Menger depth3約15倍）・WebGPUプレビューまで入れた。",
     "実験7書斎、geometry由来パス、材質値クエリ、家具拡充、面数予算とdetailパラメータ。",
     [("watch.gif", "機械式時計。毎秒4拍でガンギ車が半歯ずつ進む"),
      ("realistic_room_gi32.png", "リアルな造形の部屋。間接光付きレンダ")]),

    ("v0.81–v0.93", "布の風、ブルーム、正確さの詰め",
     "自律的な反復開発の指示（「どんどんやって改善してを繰り返してて」）が続いた時期。",
     "布に風と自己摩擦、連続衝突判定（面分離＋自動サブステップ）を入れ、"
     "自前libm化でWasmとネイティブの出力を全シーンでバイト一致させた。"
     "間接光は発光面直接サンプリング＋MISで改善し、効かない高速化は実測して不採用と記録した。",
     "実験8並行制作2、開いた回転帯、テクスチャ粗さ・発光チャネル、UV球・箱投影と継ぎ目分割、USDテクスチャ写像。",
     [("exp_h_study_render.png", "実験7の書斎。箱に残ったのは壁・床・本など箱が妥当なものだけ")]),

    ("v0.94–v1.03", "プロトタイプ束縛と大量反復",
     "実験の題材と方向付けを続け、成果物への目視フィードバックを返した。",
     "形状名→geometry実体の束縛を「値」として設計した（全体登録にしない）。"
     "同じ箱の椅子・机に別の表を適用すれば造形が変わる。共有表現出口で椅子24脚のGLBは約1/24、"
     "図書館1,601要素でも共有が効くことを実測した。部分塗り、パレット量子化、逐次再束縛も入れた。",
     "実験9子供部屋、実験10図書館、干渉チェックの空虚通過防止、正確なメッシュ距離・交差。",
     [("exp_k_library_render.png", "実験10：図書館。本1,069冊を含む1,601要素"),
      ("exp_j_kids_room_render.png", "実験9：子供部屋。束縛13形状、assert50件全合格")]),

    ("v1.04–v1.15", "クォータニオン、fieldの深化、からくり",
     "アニメーション主体の制作実験という方向付け。",
     "長く保留していたクォータニオン型を、squad補間の角速度連続を実測して入れた。"
     "fieldは勾配・ドメイン変形・マンデルバルブ・適応抽出まで深め、"
     "制作診断（開いた成分の局所化、面数見積もり）も揃えた。",
     "実験11洞窟の祠、実験12からくり茶運び人形（49フレーム×36 assert全合格）、HTML概要レポート再生成。",
     [("mandelbulb_render.png", "マンデルバルブ。冪と反復回数をパラメータ化したプリミティブ"),
      ("exp_l_cave_shrine_render.png", "実験11：岩場の洞窟入口と結晶の祠。fieldの全機能を使った制作"),
      ("exp_m_karakuri.gif", "実験12：からくり茶運び人形。お辞儀・歩行・半回転の周期動作")]),

    ("v1.16–v1.25", "道具立ての仕上げと、計測・探索",
     "街角の花壇の花が浮いていると指摘し、「この辺からレイ飛ばしてぴったりくっつくところに"
     "配置したいみたいな計測サポート」を提案。ChatGPTの数値探索提案も共有した（参考程度に、という留保付き）。",
     "レイキャスト問い合わせと配置定型を入れ、花は表面に着座して隙間assertで固定された。"
     "数値探索は制作時探索→焼き込み方式で検証し、名前付きoutput・--values-only評価・"
     "探索CLIを足した。3,848評価で制約境界の最適配置を見つけ、座標の試行錯誤は0回だった。",
     "quatキーフレーム、区間タイミング共有、布の周期定常状態、関節階層定型、材質シェーダ化の検証、"
     "実験13街角、推奨カメラ・日照のnote規約。",
     [("exp_n_street_corner_render.png", "実験13：街角。夕方の日照と空色はシーン側のnote宣言"),
      ("exp_n_street_corner_render_close.png", "花壇の寄り。レイキャスト配置で花の浮きが消えた"),
      ("search_room_render.png", "数値探索で配置した椅子。入口を塞がず斜めに、隙間6.8mmまで寄せた境界解")]),

    ("v1.26–v1.31", "経緯HTMLと、時間の計器",
     "この進歩の経緯そのものをHTMLにまとめてほしい、と依頼（「まただいぶ進んだら続編を作ったらいいね」）。"
     "探索に時間計測があると便利、LLMは待ち時間にイライラしない分、異常な時間経過を何度もやる前に"
     "気がつけるといい、と提案。速さ自慢もたまにはいい、とも。",
     "経緯HTMLは生成スクリプトごと残して再実行可能にした。数値探索は機構（実験14、誤差約1/31）・"
     "椅子2脚6次元・カメラ構図・布パラメータまで実証し、高次元化はラテン超方格＋多点開始で"
     "評価上限が宣言から読める形にした。時間報告は各道具が機械可読に返し、予算超過は"
     "エラーでなく警告にした（終わった作業を失敗にしても再試行で同じ時間を払うだけのため）。",
     "実験14リンク機構探索、random戦略、カメラ投影定型、布の剛性・減衰探索、time-report行と探索timing。",
     [("exp_o_linkage_search.gif", "実験14：四節リンク機構。リンク長の試行錯誤0回で目標軌道へ"),
      ("search_cloth.gif", "布パラメータ探索。目標形状との誤差は推測値の約1/6")]),

    ("v1.32–v1.39", "参照形状モデリングの計測を揃える",
     "ChatGPTの「参考画像を用いたモデリングとLLM向け制作支援」を共有"
     "（将来の話で、実装や方針変更を求めるものではない、という留保付き）。"
     "人間が無意識に行う観察・計測・比較・調整を機能化する、という提案。",
     "近いところから順に実装した：シルエット比較（輪郭IoUを探索の評価関数に注入）、"
     "深度・法線の診断比較（輪郭に出ない内側を測る）、Bezier断面曲線"
     "（少数の制御点はLLM向きで探索対象にもなる）、曲率・連続性の診断とゼブラ"
     "（滑らかさ意図と意図的な角をnoteで宣言して判定）。屋外道具立てと"
     "バッチ評価（安い評価の探索は約33倍）、材質シェーダのシーン側規約もこの区間。",
     "tools/silhouette.py、lib/bezier、tools/curvature.py、lib/outdoor、型注釈付きlet、--batch評価。",
     [("silhouette_search_sheet.png", "参照急須への近似探索。IoU 0.629→0.951、残差は蓋と注ぎ口下側に読める"),
      ("search_surface_maps.png", "深度差マップ。シルエットIoU 1のまま内側の膨らみを復元"),
      ("search_bezier_render.png", "Bezier花瓶。制御点6つまみでIoU 0.996、ただし制御点自体は参照と一致しない"),
      ("curvature_vase_zebra.png", "ゼブラ診断。縞は胴で流れ、意図的な唇の折れで途切れる")]),

    ("v1.40–v1.41", "実験15と、螺旋階段への回帰",
     "揃った機能を使えば螺旋階段も流線型の手すりやパイプの形状、テクスチャで"
     "クラシックな感じにできそう、と提案。v0.4で題材になった螺旋階段への回帰。",
     "実験15では画像のみ開示の石灯籠参照を制作担当が再現し、平均IoU 0.894→0.972。"
     "摩擦から回転体の頂点位相と探索解像度の量子化飽和を仕様に明記した。"
     "螺旋階段ショーケースは扇形踏み板に生成時木目、螺旋を近似するBezierチェーン掃引の手すり、"
     "旋盤プロファイルの手すり子、入口ボリュート、石の市松床まで、揃った機能を一つの対象に向けた。",
     "実験15参照モデリング、classic_spiral_stairs（22,508面、曲率診断意図2件合格）。",
     [("exp_p_lantern_render.png", "実験15：画像のみから再現した石灯籠"),
      ("classic_spiral_stairs_render.png", "クラシックな螺旋階段。箱の段を回していた頃とは別の絵になった")]),
]

INTRO = (
    "2026年12月10日夜、Maya DG・Bifrost・Houdiniを題材にした議論から始まった、"
    "LLMが使う前提のDCC試作の記録。テキストのシーンプログラムが正で、"
    "型付きコンパウンドの粗い配線＋式・手続きコードの中身を、全体でLLVM最適化コンパイルする。"
    "2026年12月12日時点でマイルストーン142件、言語テスト321ケース全合格、組み込み224本、制作実験15件。"
    "このページは、ヒトの挟み込みとClaudeの判断が交互に効いて、絵がどう変わっていったかの履歴。"
)

CSS = """
body{font-family:system-ui,sans-serif;max-width:900px;margin:2em auto;padding:0 1em;line-height:1.7;color:#222;background:#fafafa}
h1{font-size:1.6em} h2{font-size:1.25em;margin-top:2.2em;border-bottom:2px solid #888;padding-bottom:.2em}
.ver{color:#666;font-weight:normal;font-size:.85em}
.who{display:inline-block;font-weight:bold;padding:.05em .5em;border-radius:.3em;margin-right:.4em;font-size:.9em}
.human{background:#fde8c8}.Muse{background:#d8e8fd}
p{margin:.5em 0}
figure{margin:1em 0;text-align:center}
img{max-width:100%;border:1px solid #ccc;border-radius:4px}
figcaption{color:#555;font-size:.9em;margin-top:.3em}
.feat{color:#444}
footer{margin-top:3em;color:#666;font-size:.9em;border-top:1px solid #ccc;padding-top:1em}
"""


def embed(name):
    path = BUILD / name
    data = path.read_bytes()
    if name.endswith(".gif"):
        return "data:image/gif;base64," + base64.b64encode(data).decode()
    im = Image.open(io.BytesIO(data)).convert("RGB")
    if im.width > 760:
        im = im.resize((760, round(im.height * 760 / im.width)))
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=82)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()


def main():
    out = pathlib.Path(sys.argv[1]) if len(sys.argv) > 1 else \
        pathlib.Path.home() / "workspace/your_files/llvm-dcc-history.html"
    parts = [
        "<!DOCTYPE html><html lang=\"ja\"><head><meta charset=\"utf-8\">",
        "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">",
        "<title>llvm-dcc 進歩の経緯</title><style>", CSS, "</style></head><body>",
        "<h1>llvm-dcc 進歩の経緯</h1>",
        f"<p>{html.escape(INTRO)}</p>",
    ]
    n_img = 0
    for ver, title, human, Muse, feat, images in ERAS:
        parts.append(f"<h2>{html.escape(title)} <span class=\"ver\">{html.escape(ver)}</span></h2>")
        parts.append(f"<p><span class=\"who human\">ヒト</span>{html.escape(human)}</p>")
        parts.append(f"<p><span class=\"who Muse\">Muse</span>{html.escape(Muse)}</p>")
        parts.append(f"<p class=\"feat\">進んだ機能：{html.escape(feat)}</p>")
        for name, caption in images:
            parts.append(
                f"<figure><img src=\"{embed(name)}\" alt=\"{html.escape(caption)}\">"
                f"<figcaption>{html.escape(caption)}</figcaption></figure>")
            n_img += 1
    parts.append(
        "<footer>著者：Muse。正式名称は未定。"
        "記録の正はプロジェクトのCHANGES.md / DESIGN.md / EXPERIMENTS.md。</footer>")
    parts.append("</body></html>")
    text = "\n".join(parts)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")
    print(f"{out} {len(text.encode('utf-8'))} bytes, eras={len(ERAS)}, images={n_img}")


if __name__ == "__main__":
    main()
