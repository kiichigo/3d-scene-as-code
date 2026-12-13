# llvm-dcc prototype

多視点・深度・法線・部品IDの出力は [常駐WebGPUプレビュー](tools/WEBGPU.md) を参照。

LLMが使う前提のDCC試作。型付きポートを持つコンパウンドの粗い配線＋
本体は式・手続きのコード、全体をLLVMで最適化コンパイルして境界を消す。
成果物は再現性・編集可能性のあるシーンプログラム（テキストが正）。

著者向け仕様は [SPEC.md](SPEC.md)、設計判断は [DESIGN.md](DESIGN.md)、
検証と改善の履歴は [CHANGES.md](CHANGES.md)、
記述しやすさの実験記録は [EXPERIMENTS.md](EXPERIMENTS.md)。
Dot（つむぎ）の[木製ベンチと可動ライトの制作レポート・実行例](examples/dot/)も参照。

## 現在地（v1.44、2026-12-12）

2026-12-10夜に着手し、制作課題駆動の検証・改善ループで
マイルストーン144件（v0.1〜v1.44、タグ138件）を積んだ時点。
規模の実測：組み込み224本、言語テスト321ケース、
ツール検証群23本、実験15件。コード行数はコンパイラ
（dcc.py＋dcc/）約6,700行、道具（tools/）約11,600行、
ランタイムC約11,700行、シーンプログラム139ファイル
（lib 35・examples 87・experiments 17）約23,700行、
テスト（tests/*.py＋cases）約17,100行。
v1.20以降の軸は3つ。計測（v1.23 view note、v1.24
レイキャスト：座標の推測を表面の実測に置き換える）、
数値探索（v1.25〜v1.30：LLMの試行錯誤のうち数値的に
解ける部分を制作時探索に任せ、結果と条件をコードに
焼き込む。家具配置・機構・カメラ構図・布パラメータで
実証）、時間報告（v1.31：実行時間を機械可読に返し、
異常な時間経過を繰り返す前に気がつける形）。
進歩の経緯HTML（v1.26初版、v1.42でv1.41まで続編、
tools/make_history.py で再生成可能）もこの区間。
残候補の優先順位は DESIGN.md「v1.42時点の残候補」に
再評価して記録した（正式名称はユーザー判断待ち）。
直近は概要レポート更新（v1.44：tools/make_overview.py を v1.43 状態に更新し、サンプル52点（街角・からくり・クラシックな螺旋階段・石灯籠・急須シルエット等を追加）で llvm-dcc-overview.html を再生成、9,374,529バイト、再実行バイト同一、外部参照なし）。その前は参照モデリングの残摩擦（v1.43：実験15の残候補
3件。surface_loss の由来パス群別内訳（寄与順、合計は
surface_loss と一致、探索には surface_contrib_<group>
として注入）、探索開始点への現在既定値候補
（start_from_defaults、--list-params から読む）、
surface.intent の部分指定（path#cap / path#side
セレクタで混合部品を宣言、石灯籠の軸で意図13件合格））。
その前は進歩の経緯HTML続編と整理8（v1.42：時代区分
14件・代表画像28点に拡張）。その前はクラシックな
螺旋階段のショーケース（v1.41：
ユーザーの提案で、揃った機能を一つの馴染みのある対象に
向けた実例。扇形踏み板に生成時木目、螺旋を近似する
Bezierチェーン掃引の流線型手すり、旋盤プロファイルの
手すり子と装飾支柱、真鍮の下桟・蹴込み、入口の
ボリュート、石の市松床。material.shader note で
木・石パターンを宣言し、view note で夕方の光。
22,508面、曲率診断の意図2件合格、レンダ目視確認済み）。
その前は実験15「参照形状からのモデリング」（v1.40：
自前生成の石灯籠参照を画像のみから再現し、平均IoU
0.894→0.972、surface_loss 0.125→0.065。摩擦から
回転体の頂点位相と探索解像度の量子化飽和をSPECに
明記）。その前は曲率・連続性の診断（v1.39：参照なしで形状自体の
曲面品質を測る tools/curvature.py。由来パス群ごとに
G0開いた辺・非多様体辺、G1二面角分布と鋭い辺の長さ割合、
角度欠損・余接平均曲率、G2代理の曲率変動を返し、
surface.intent note で滑らかさ意図／意図的な角を宣言して
判定する。群境界の辺は別報告で判定に入れない。
ゼブラ診断PNG付き。Bezier花瓶の実例で胴 p95 12.3度・
鋭い辺0、唇の折れ70度、意図3件合格）。
その前はBezier断面曲線（v1.38：少数の制御点で書ける曲線は
LLM向きで探索対象にもなるという提案への第一歩。
lib/bezier が2次/3次Bezierと区分3次チェーンを既存の
lathe/extrude/sweep 点列へ標本化する定型で、新しい型は
作らない。参照花瓶へ制御点6つまみをシルエット探索し
1,040評価で IoU 0.700→0.996。形は復元したが制御点は
参照と一致せず、シルエット等価は制御多角形を一意に
決めないことを記録した）。
その前は深度・法線の診断比較（v1.37：シルエットの制限
「輪郭に出ない内側は測れない」への次段。同じ直交投影
フレームで可視表面の深度・法線マップをラスタ化し、深度差
MAE と法線平均角度、無次元の depth_loss / normal_loss /
surface_loss を返す。探索宣言の "surface": true で合成
output として注入され、額縁レリーフの実例では正面
シルエット IoU 1 のまま内側の膨らみ4つまみを深度・法線
だけで探索し、787評価で surface_loss 0.0766→0.00022、
参照形状をほぼ復元した）。
その前はシルエット比較の試作（v1.36：ChatGPT提案の参考画像
モデリング支援の計測の核。tools/silhouette.py が参照形状と
候補形状を直交投影して輪郭マスク化し、ビューごとの IoU・
Dice・面積比・重心/bbox差を返す。探索宣言の "silhouette"
で silhouette_iou/loss が合成 output として注入され、形状
差分がそのまま評価関数になる。参照急須へのパラメトリック
急須6つまみの近似で1,168評価・約49秒、IoU 0.629→0.951。
写真入力・カメラ推定は将来課題として未着手）。
その前は材質シェーダ指定のシーン側規約（v1.35：v1.21で
未決だった指定の置き場所を material.shader note 規約に
決め、対象付き note の対象＝由来パス接頭辞、対象なしは
shape= 形状名指定、複数指定・最長接頭辞優先・厳密解釈。
プレイグラウンド生成が --values-only 評価から note を読む
ので宣言のあるシーンはフラグ無しでシェーダ付きHTMLに
なり、--material-shader は上書き、--no-material-shader は
無視。2つ目のパターンとして石 stone_factor（fbm の
まだら＋暗い脈）を lib/procedural に追加し、生成時評価と
シェーダ評価が要素中心で一致する形を実例で固定した）。
その前は数値探索の評価費用（v1.34：ランタイムに --batch
評価を追加し、探索の候補列を1プロセスへパイプラインする
形にした。椅子配置は1.21ms→0.037ms/評価で探索全体
5.15s→1.08s、カメラ構図は30.9ms→22.7ms、布は166ms→
164msでほぼ不変。結果は従来経路と同一で、宣言の
"batch": false で戻せる）。その前は屋外制作の道具立て
（v1.33：実験13の摩擦への
手当て。区間記述の箱 box_interval 系と街路樹・街灯・
ベンチ等の街路家具を lib/outdoor に抽出し、街角シーンは
1,047→675行で数値出力ほぼバイト同一。型注釈付き let
`let cols: i32 = 9;` を言語に追加し、個数に名前を付けて
range や % に渡せるようにした。混在部品を束ねる型は
作らない判断を DESIGN に記録。言語テスト321ケース）。
その前は節目の整理7（v1.32、ドキュメントのみ）。
その前は時間報告（v1.31：ユーザーの提案で、主要道具が
実行時間を stderr の機械可読な1行 `time-report {JSON}` で
報告する形にした。dcc.py は compile/run、render.py は
scene_eval/render/write、preview系は scene_eval/draw の
フェーズ別。予算は --time-budget / 環境変数
DCC_TIME_BUDGET_S / 探索宣言 time_budget_s で宣言でき、
超過は警告であってエラーではない。探索結果には timing
オブジェクト（総時間・コンパイル時間・1評価費用の分布・
計画費用の見積もり・警告）が付く。bench には highlights
も追加。言語テスト318ケース、ツール検証群21本）。
その前は布パラメータの探索（v1.30：風を受けるカーテンの
bend／wind_drag／gust／stiffness／damping の5次元を、
t=2.0 の裾の膨らみ・持ち上がり・揺れの目標形状に対して
探索。ソルバのつまみを公開する cloth_at_tuned を lib に
追加した。569評価・約98秒（中央値170ms/評価：候補ごとに
fold シミュレーションを t=0 から積分する費用が支配的で、
チェックポイントキャッシュは調整パラメータがキーに入る
ため候補間では効かないことを実測）。objective は事前の
推測値0.114から0.0187へ。結果は既定値に焼き込み、条件は
search note と assert に残した。言語テスト318ケース、
ツール検証群20本、探索検証63件）。その前はカメラ構図の
探索（v1.29：投影計算を lib/camera
（camera_eye / camera_project_point / camera_project_bounds）
としてシーン側に置き、街角シーンでカフェが画面右寄り
（中心NDC (0.34, 0.06)）・高さ0.78に収まるカメラを
6次元（方位・仰角・距離・画角・注視点x/z）で探索。
992評価・約32秒、中心誤差0.0009・大きさ誤差0.0003。
結果は cam_* 既定値と view.camera note の両方に焼き込み、
条件は search note と assert に残した。言語テスト318
ケース、ツール検証群20本、探索検証59件）。その前は
数値探索の高次元化（v1.28：実験14の残課題への
手当て。tools/search.py に strategy random を追加し、
範囲中心＋ラテン超方格標本（自前 splitmix64 でシード
固定・再現可能）と多点開始の座標パターン精密化
（開始点ごとの評価予算上限付き）で、総評価回数が
samples + starts*refine_evaluations 以下と宣言から事前に
読める形にした。既存グリッド方式は互換維持。6次元の
椅子2脚同時配置（examples/search_two_chairs、グリッド
なら約1,412万候補）で計画上限2,928・実際2,908評価・
約4.0秒で制約境界の解を求めて焼き込み、再実行で完全
一致、シード違いのばらつきも小さいことを実測。解なしは
infeasible_in_samples と区別する。言語テスト317ケース、
ツール検証群20本、探索検証54件）。その前は実験14
「数値探索を使った制作」（v1.27：制作担当に
SPEC.md と lib/*.scene のみを渡し、四節リンク機構の
リンク長4パラメータを tools/search.py で探索して
カップラ点のD字軌道を目標に合わせる課題。6,897評価・
約12秒で objective 0.13742→0.00443、制約9件全て充足、
LLMのリンク長試行錯誤は0回。最大の摩擦は探索宣言JSONの
スキーマがSPECに無いことで、SPECにスキーマ全体を明記し、
search.py の --help・宣言の厳密検証・feasible_count の
二重計上修正も入れた。言語テスト317ケース、ツール
検証群20本）。その前は進歩の経緯HTML
（v1.26：時代区分11件にヒトの挟み込み・Museの判断・
代表画像20点を添えた履歴ページ、tools/make_history.pyで
再生成可能）。その前は数値探索による制作支援の実験
（v1.25：ChatGPT提案の検証。LLMの座標試行錯誤を処理系に
任せる制作時探索で、名前付き output
（`output "pen" ...;`）で制約違反・誤差の大きさを公開し、
--values-only 評価（形状出力を止めて数値だけ返す）と
tools/search.py（決定的グリッド＋パターン探索、結果は
機械可読JSON）を追加。試金石は部屋への椅子1脚配置で、
3,848評価・約5.2秒で制約境界の解を求めて既定値に焼き込み、
探索条件は note/assert で残した。解なしは
infeasible_in_grid として解の不存在と区別する。
言語テスト317ケース、ツール検証群20本）。
その前はレイキャスト配置サポート
（v1.24：ユーザーの「花壇の花が浮いている。座標を考えて
置くため表面への配置が苦手」への手当て。geometry /
instances それぞれに `_raycast_distance / _normal / _path`
の問い合わせ6本（組み込み224本）を追加し、表面までの
距離・法線・由来パスを測れるようにした。ミスは距離 +inf・
法線零・空パス。`lib/raycast.scene` に混在支持の
`raycast_scene`、grounded の表面版 `grounded_on(_mesh)`、
法線合わせ `aligned_on(_mesh)` を置き、ミスでは部品不変＋
hit=false で assert に捕まえる。実験13の花壇の花を
レイキャスト配置に書き換えて浮きを解消し、隙間 assert
2件追加で計44件全合格（面数・干渉 cross 0 不変、レンダ
目視確認）。実例 examples/raycast_placement.scene。
言語テスト315ケース、ツール検証群19本）。
その前はシーン推奨カメラと日照指定
（v1.23：実験13の摩擦への手当て。言語文でなく note 規約
`view.camera` / `view.sun` / `view.sky` で推奨カメラ・
太陽方向と色・空色を宣言し、レンダラとプレビューが読む。
優先順位は明示フラグ ＞ view note ＞ 固定既定値、
`--no-view-notes` で無視可能。予約接頭辞の解釈は厳密で
綴りミスは道具側エラー。view note の無いシーンは従来と
バイト同一。街角実例に後付けして夕方の太陽で再レンダ。
言語・ランタイム無変更、言語テスト313ケース、
ツール検証群19本）。
その前は実験13「屋外シーンの新規制作（街角）」
（v1.22：制作担当に SPEC.md と lib/*.scene のみを渡し、
道路2本・歩道・建物2棟・植栽3種・発光街灯・小物6種・
遠景ビル群のジオラマ型街区を新規制作。instances
338要素・合計17,892面（予算20,000）、assert 42件全合格、
note 8件、干渉 cross 0、コンパイルエラー1件・修正
4ラウンド。摩擦は表現不能ではなく屋外の定型の不在
（区間記述の箱、instances/geometry混在部品、屋外用lib、
空・推奨カメラ・日照の指定手段）に寄り、SPEC の
回転符号とレンダラ注記を補い、大きなものは DESIGN
残候補11「屋外制作の道具立て」に記録。言語・
ランタイム無変更、言語テスト313ケース、ツール検証群
19本）。
その前は材質シェーダ化の実現可能性検証
（v1.21：残候補2の前半。木目1パターンの位置→色式を
WGSLフラグメントシェーダとして生成し、由来パス接頭辞で
指定した要素をプレイグラウンドのWebGPU描画が
フラグメント単位で再計算する。整数格子ハッシュは
ランタイムと同一なので要素中心では生成時材質色と一致し、
既存集合の後付け塗り替えがビュー側で成立した。
三平面は体積パターンには不要と判断。指定の置き場所
＝シーン側規約と他パターンは残る。実例
examples/material_shader.scene＝左が生成時評価・右が
シェーダ指定の床。組み込み218本、言語テスト313ケース、
ツール検証群19本）。
その前は節目の整理6
（v1.20、ドキュメントのみ：v1.01〜v1.19の完了分を
DESIGN.md「v1.20時点の残候補」に棚卸しし、規模を実測で
訂正した）。
その前は関節階層の定型
（v1.19：実験12の摩擦の最後の1件への手当てで、残候補11は
全件手当て済みになった。言語機能でなく lib 定型として
新規 `lib/joint` に joint_child / joint_pivot(_quat) /
joint_chain(_quat) を追加。親は mat4 の値として明示的に
渡し、階層は値のデータフローそのもの。からくり実例の
合成15箇所を書き換え、49フレームの数値出力は note 文言
以外バイト一致（記述行数は32→43行に増え、減ったのは
支点の符号・合成順序・親の帰属の再導出）。実例
examples/joint_chain.scene＝3リンクアーム。
組み込み218本、言語テスト313ケース）。
その前は布の周期定常状態
（v1.18：実験12の摩擦の最後の1件への手当て。
`lib/cloth` の `cloth_at_periodic` は突風を整数
`gust_cycles` で指定して外力をループ周期に正確に
一致させ、warmup 周期ぶん過渡を積分してから位相を
読む。`seam` ポートで残った巻き戻しの跳びを assert
でき、実例カーテンは warmup 3周期で seam 約0.9mm。
組み込み218本、言語テスト311ケース）。
その前は2点間円柱と区間タイミング共有
（v1.17：実験12の摩擦の残り2件への手当て。どちらも言語
機能でなく lib 定型。`lib/parts` の `cylinder_between`
（箱セグメントの geometry 版、基底は `lib/segment` の
`segment_frame` を共有）と、新規 `lib/timing` の
`segment_at` / `segment_u` / `segment_pulse` 系で境界
時刻列を1つの値として全チャネルで共有する。からくり
実例を書き換え、私的な時刻リスト3本と手書き基底が
消えた（49フレームの output と assert 1,764件は完全
一致、頂点は最終桁差のみ）。実例 examples/timing.scene
＝踏切ゲート。組み込み218本、言語テスト309ケース）。
その前は quat 配列とキーフレーム
（v1.16：実験12の摩擦への手当て。`quat` を配列要素型化し
`quat[]` キー姿勢列と `keyframe_quat` / `_smooth` /
`_catmull` を追加。無印は最短弧 slerp、`_smooth` は
キーで角速度0、`_catmull` は log 写像角速度接線＋球面
Bézier で `keyframe_mat4_catmull` の回転部分と同一構成。
からくり実例の頭のお辞儀を手書き slerp から書き換え、
49フレームの数値出力は note 文言以外バイト一致。
組み込み218本、言語テスト307ケース）。
その前は実験12＝アニメーション主体の新規制作
（v1.15：SPECとlibのみを渡した制作担当が、周期12秒の
からくり茶運び人形＝歩行・お辞儀・お盆の水平維持・
往復と方向転換、手法4種（キーフレーム・機構・IK・
クォータニオン）を制作。49フレーム全 assert 1,764件
合格、干渉 cross 0、コンパイル失敗0回。最大の摩擦は
preview_gif が geometry を描かず人形の消えたGIFが
正常終了で生成されることで、preview_iso／preview_gif が
geometry 出力も描くよう修正した。残る摩擦は関節階層・
区間タイミング共有等で DESIGN
残候補11へ。生成物は build/exp_m_karakuri.gif 等）。
その前はプレビューと構造差分のプロトタイプ対応
（v1.14：preview_iso／preview_gif／preview_geometry が
instanced 要素を箱でなくプロトタイプ実体で描く。部分塗り・
鏡像・空束縛の抑制までベイク意味論通りで、非 instanced
シーンの出力は従来とバイト同一。構造差分はプロトタイプ
定義（形・材質表・パス表・部分塗りの範囲）と要素の束縛
有無も比較し、要素行が不変でもプロトタイプだけの変更を
prototype-changed／binding-changed として報告する。
生成物は build/instanced_chairs_iso.png 等）。
その前はプレイグラウンドのプロトタイプ実体描画
（v1.13：instanced ブロックのプロトタイプ定義をパースし、
束縛要素を箱でなく実体で描く。部分塗り（v1.02）の
材質解決・鏡像の巻き反転・空束縛の抑制・未束縛は箱、
までベイク意味論通りで、WebGPU／Canvas 2D 両経路。
椅子24脚は展開90,432面＋未束縛箱12面＝ベイク90,444面と
一致し、頂点構築は中央値約30ms（図書館105,712面で
約54ms。面ごとの配列確保をスカラー化して半減）。
生成物は build/instanced_chairs_playground.html 等）。
その前は構造化出力の導入判断（v1.12：現在の最大規模
＝図書館1,601要素・書斎83,500面でテキストパースと
頂点構築・評価を再実測。instance規模ではパースは
評価＋頂点構築の1〜3%で、geometry規模でも評価＋
頂点構築には届かないため、構造化ABIは見送り継続。
代わりに host_write の一括デコードとパース高速化で
テキスト経路を直し、導入条件を精密化して記録）。
その前はHTML概要レポートの再生成（v1.11：生成スクリプトを
`tools/make_overview.py` として再作成し、レポートを
v1.10時点・サンプル40件に更新）。
直近の積み上げはfield制作の診断
（v1.10：実験11の摩擦2件への手当て。抽出面数の事前
見積もりクエリ2本＝cells 32以下の count-only probe 抽出を
面積則でスケールし適応版は tolerance も解像度比の2乗で
スケールして細分化の止まり方を揃える。崖の場で見積もり
78,945対実際84,950面、球・ブロブで1割以内。フラクタル
表面では数倍過小になる限界も実測して明記。開いた
メッシュの局所化クエリ7本＝成分・開いた成分・境界辺・
非多様体辺の数、開いた辺のAABB、切れた抽出箱の面を
名指しする軸マスク。部品名は由来パス部分選択との合成で
読む。実例 field_diagnostics で予算反復とクリップ診断を
assert化）、
実験11＝field主体の新規制作
（v1.09：SPECとlibのみを渡した制作担当が、硬いCSG 3種・
smooth合成3種・ドメイン変形3種・勾配配置28個・適応抽出を
すべて使って「岩場の洞窟入口と結晶の祠」を制作。assert
36件全合格、113,638面、コンパイル失敗0回。摩擦は表現力で
なく観測側で、適応抽出の面数の読み方と閉性の切り分け定型を
SPECに追記し、面数の事前見積もりと開いた成分の診断を
残候補11に記録）、
fieldの適応的抽出
（v1.08：`field_to_geometry_adaptive(f, min, max, cells,
tolerance)`。表面近傍だけ八分木で細分化し整合四面体
メッシュをマーチングする。26方向2:1バランスと大域的な
中点定義で閉性は構成上保たれる。cells は最細分割数で
上限1024（一様抽出の192超え）、tolerance > 0 は接平面が
角の値を予測できる平坦部で細分化を止める。実測は球で
273,336面→17,160面（tol 0.005、体積誤差0.33%）、
ブロブで143,540面→33,876面、マンデルバルブは tol 0 で
一様128と同一メッシュ503,088面を2.63秒（一様3.77秒）、
tol 0.02 で481,256面・1.80秒、cells 256 で2,849,354面が
閉じて出る。デュアルコンタリングは閉性が符号配置依存に
なるため退けた）、
マンデルバルブ
（v1.07：`field_mandelbulb(power, iterations)`。脱出時間
反復の距離推定を返すパラメータ化プリミティブで、著者定義の
任意距離関数は関数値が無い言語では値意味論を壊すため退けた。
厳密なSDFではなく符号が内外判定、勾配は反復への自動微分、
固体ボックス[-2,2]^3・下界係数1/4で加速と整合。実例は
power 8＋power 3 の2個体213,228面、抽出費用はcells 48で
46,620面・0.25秒から128で503,088面・3.93秒）、
fieldのドメイン変形
（v1.06：`field_twist`（Y軸ねじり）・`field_bend`（X軸を
円弧に曲げる、軸上で弧長保存）・`field_mirror`（平面での
折り畳み、距離は厳密）。子を変形した点で評価し符号は
厳密、距離の歪みは勾配の長さに出る。加速の下界は
twist/mirror が子の係数のまま、bend はリプシッツ由来の
κ < 1 を導出してバイト一致を維持。実例 field_warp は
ねじれた柱・曲がった梁・ミラー対称図形）、
fieldの勾配とsmooth intersect
（v1.05：`field_gradient(f, p)` は式木を解析的に微分した
勾配で、有限差分の eps が無くスケールによらない。正規化は
せず、ブレンド内部・非一様スケール下の長さ圧縮も返す
（法線は `normalize()`、表面射影は Newton 法の定型）。
`field_smooth_intersect(a, b, k)` は smax ブレンドで交差の
縁が内側に丸まる（最大 k/4、支配域では大きい方の入力
そのもの）。加速の clamp 窓伝播・下界・勾配の枝刈りまで
整合させ、加速／非加速バイト一致を検証に固定。実例
field_gradient は小石2個（硬／滑らか）と、勾配方向に
ピン42本を植えたメタボール塊。ついでに `f32 * vec3` の
コード生成バグを修正）、
クォータニオン型
（v1.04：単位クォータニオン `quat` 型を導入し、キーフレーム
補間がランタイム内部で使ってきた slerp / log / exp を
著者側に公開。構築で単位を保証し（成分を直接書く構築子は
無い）、合成は `a * b`、方向の回転は `q * v`、変換は
`mat4_of(q)` / `frame_of(q)` / `quat_of_mat4` /
`quat_of_frame`。log クォータニオンスプラインが
シーンコードで書けるようになった。実例 quat_motion は
4姿勢キーを巡る機体で、squad 補間と素の slerp の角速度の
跳びが 0.049 対 1.98 rad/s。fold 状態・checkpoint 対象）、
パス付き要素数クエリと逐次再束縛
（v1.03：`instances_pathed_count` /
`instances_unpathed_count` で「全要素が識別されている」を
1行のカバレッジ assert に。同一ブロック内・同型の逐次
let 再束縛を許可し、塗りチェーンと束縛表構築の入れ子を
1行1変換の線形形式にした。シャドウイング禁止の核
（入れ子からの外側再束縛・型変更）は維持。摩擦の発生
箇所6シーンを書き換えて出力バイト一致を確認）、
要素材質の部分塗り
（v1.02：`prototypes_bind_paint(table, "book", proto,
"cover")` で要素材質をプロトタイプ内部パスの範囲にだけ
適用し、残りはプロトタイプ面材質を保持。本の表紙色だけ
要素ごとに変えてページ・帯は固定、という実験10の摩擦を
解消。塗り範囲は束縛ごとに固定されるため共有出口の
バリアント数は全面上書きと同じ（本72冊の実例で
メッシュ8・材質10と同数、GLB差4バイト））、
プロシージャル材質のパレット量子化
（v1.01：生成面3種 `checker_floor` / `plank_floor` /
`panel_wall` に `palette` 引数を追加し、色を駆動する
スカラー係数を段数に量子化。0 = 連続で従来とビット同一。
実験10の図書館は床 palette 8 で材質269→111個、
GLB 443,088→400,480バイト）、
実験10＝大量反復シーン（v0.99：SPECとlib
のみを渡した制作担当が instanced 文＋束縛20形状で図書館の
書架列を制作。本1,069冊を含む要素1,601個、assert 27件
全合格、干渉 cross 0、glTF 443KB／USD 1.46MBでベイク版の
約1/8。材質の一意性が共有を殺すことを実測し、色の量子化
指針を SPEC に追記）、
共有表現出口の判断と実装（v0.98：USD
PointInstancer／glTF EXT_mesh_gpu_instancing は TRS 配列
形式で一般 mat4・要素識別・要素材質・内部パスが落ちる
ため主形式に採らず、`instanced parts with table;` 文＋
シーングラフ共有を実装。glTF は共有メッシュ＋要素ノード、
USD は instanceable 参照プリム。椅子24脚・313要素で
GLB 93KB（ベイク版2.2MBの約1/24）、USDA 211KB
（9.0MBの約1/43）。pxr と独立デコーダで読み戻し検証）、
メッシュ間距離問い合わせの最小形（v0.97：
`geometry_distance` / `geometry_intersects` で表面同士の
正確な最小距離と三角形交差判定。AABBプロキシの偽陽性を
解消し、「隙間0.38」「載っているが沈んでいない」を
assertで言える。両メッシュBVHのbest-first走査で
65k面同士の球が約0.08秒）、
干渉チェックの空虚な通過の防止（v0.96：CLI
`--check-overlap` が geometry 出力も走査対象になり、
パスグループ内の連結成分ごとの AABB で要素粒度を回復。
ベイク出力のみの子供部屋が診断用コピー無しで
internal 7 / cross 0 を出し、比較対象が無いチェックは
`result no-targets`＋終了コード2で通らなくなった）、
実験9＝プロトタイプ束縛を使った子供部屋の新規制作
（v0.95：SPECとlibのみを渡した制作担当が箱部品153要素を
13形状の束縛でベイクし34,068面、assert 50件全合格、
コンパイル失敗0回。干渉CLIがベイク出力のみのシーンで
空虚に通る問題を発見）、
プロトタイプ束縛の最小形（v0.94：形状名→geometry
の束縛表 `prototypes` 型を値として持ち、
`instances_to_geometry(parts, table)` で適用。束縛された
形状は単位箱空間で造形した実体を要素トランスフォームで
ベイクし、未束縛は箱のまま。全体登録は無く、束縛の意味は
適用点でだけ決まる。箱の椅子4脚と机の実例で59要素が
708面→17,348面）、
間接光の発光面直接サンプリング（v0.93：--giの発光成分
だけMIS合成、同じNでRMSE約11〜25%減。ただし同じ時間
なら旧推定のN倍増が勝つ場面もあると実測を記録）、
布の連続衝突判定の最小形（v0.92：質点対三角形の面分離＋
速度に応じた自動サブステップで、折り畳みシートの
すり抜けを塞いだ）、
USD側テクスチャ写像（v0.91：ベイク結果をUSDA＋PNG群でも
出せる。UsdPreviewSurface＋UsdUVTexture接続、PNGはGLB
出口と共通、実pxrで読み戻し検証済み）。
v0.81〜v0.90の積み上げは布の風と自己摩擦（v0.81）、
ブルームとGI高速化の検討（v0.82：ブルーム実装、GIの
安い高速化・デノイズは実測して不採用）、自前libm化による
Wasm完全一致（v0.83：全65シーンでネイティブとバイト
一致）、実験8＝並行制作2（v0.84：玄関とダイニングを
盲検並行制作し無編集統合、名前衝突なし）、開いた回転帯の
定型（v0.85：`geometry_lathe_shell`）、テクスチャベイクの
粗さ・発光チャネル（v0.86）、UV投影の追加（v0.87：
球＝経緯度投影、箱＝支配軸投影）、レンダラのテクスチャ
サンプリング（v0.88：ベイク済みGLBを直接レンダして
面材質版と一致確認できる。地球儀・木箱とも平均絶対差
2/255未満）、UV継ぎ目頂点の分割（v0.89：円筒・球の
割り当てが継ぎ目頂点をu+1複製に分け、ベイク`--wrap`も
レンダ`--texture-wrap-u`も不要に）、節目の整理4（v0.90）。
v0.68〜v0.79では、機械式時計のアニメーション（v0.68）、
丸み付き形状と造形部品ライブラリ（v0.69）、リアルな
造形の部屋（v0.70）、レンダラの1バウンス間接光（v0.71）、
UVとテクスチャベイク（v0.72）、field評価の加速（v0.73）、
実験7＝造形部品主体の書斎制作（v0.74）、geometryの
由来パスと部分選択（v0.75）、材質の値の問い合わせ
（v0.76）、家具ライブラリ拡充（v0.77）、面数予算の
見積もりと分割数調整（v0.78）、WebGPUプレビュー
（v0.79：深度バッファ描画＋Canvas 2Dフォールバック。
ブラウザ実機は未検証）を積んだ。

- 型：`f32` / `i32` / `bool` / `vec3` / `mat4` /
  `frame`（剛体接続フレーム、v0.60）/
  `quat`（単位クォータニオン、v1.04）/ `instances` /
  `splats` / `geometry` / `field` / `shape`（形状名の値、v0.51）/
  `path`（由来パスの値、v0.52）/
  `prototypes`（形状名→geometry束縛表、v0.94）/
  配列（`f32[]` / `quat[]` 等）。組み込み224本（全一覧は SPEC.md）。
- 機能：import、名前付き引数・return、collect / fold
  （checkpointキャッシュ付き）、時間入力 `scene(t)` と
  型付きシーン引数（既定値・範囲付き、`--param` /
  `--list-params`、ホスト export `dcc_param_*`、v0.64）、
  由来パス（番号セグメント形と、読みやすい
  `chair1` 形の番号付き命名 v0.55。geometry は面グループ
  単位の由来パス＋部分選択 v0.75）と部分差し替え、構造的差分、干渉チェック
  （geometry 同士／instances とのグループAABBプロキシ含む）と
  正確なメッシュ間距離・交差問い合わせ（v0.97）、接続座標系（接続口の `frame` 型付け v0.60）、
  キーフレーム補間（線形／smoothstep／Catmull-Rom）、
  色・材質属性（発光 v0.57 含む）とカバレッジ／値の
  問い合わせ（発光数・透明数・最大発光・最小不透明度、v0.76）、
  意味的注釈（note）、
  前提条件（require）。lib には椅子・机・階段・部屋・壁・IK
  （6DOF含む）・スキニング・クランク機構・布シミュレーション・
  地面パッチと接地の定型（v0.58）、箱部品の geometry 化
  （instances_to_geometry、v0.59）、フラクタル図形の反復展開
  （木・シェルピンスキー四面体・Menger スポンジ、v0.61）、
  プロシージャルマテリアル（位置ベースの色、決定的
  hash01 / noise_f32、v0.62）、geometry頂点UV
  （平面／円筒／球／箱投影の明示割り当て、v0.72/v0.87）等。
- 出口：USD（USDA、pxr実検証済み。Maya / UE の共通分母）、
  glTF 2.0（GLB、UE / Unity 向け）、OBJ（.mtl付き）、
  PLY（3DGS形式）。UV付きgeometryは glTF TEXCOORD_0 /
  USD primvars:st / OBJ vt で出て、面材質をテクスチャに
  焼くベイクツール（tools/bake_texture.py、v0.72）で
  材質数を1個に畳める。粗さ・発光もばらつけば
  metallicRoughness / emissive テクスチャに焼く（v0.86。
  一様ならパラメータのまま）。ベイク出口はGLBと
  USDA＋PNG群の2つで、PNGは共通（v0.91。USD側は
  UsdPreviewSurface＋UsdUVTexture、wrap repeat、
  sRGB/raw色空間、発光scale。実pxr検証済み、
  実エディタ取り込みは未検証）。プロシージャルはベイク前提で、
  シーンプログラムが正、出口は評価結果のスナップショット。
  `--collision` でコリジョンも出せる（USDはUsdPhysics、
  glTFはextras規約。除外は形状名／由来パス。実エディタ
  取り込みは未検証）。
  自前レンダラと各種プレビューは検証用ビュー
  （レンダラは --gi N で1バウンス拡散間接光、v0.71。
  発光成分は発光三角形の直接サンプリングとMIS合成、v0.93。
  --bloom S で発光部の滲み、v0.82。どちらも既定オフで
  従来とバイト同一。ベイク済みGLB／glTFも直接描けて
  テクスチャサンプリングで出口を検証できる、v0.88）。
  Wasm評価（ブラウザ動作）の実現可能性を検証済み
  （`tools/wasm/`、freestanding wasm32、モジュール数十KB。
  v0.83の自前libm化でネイティブと全実例バイト一致）。
  単一HTMLのブラウザプレイグラウンドも生成できる
  （Wasm base64埋め込み＋シーン引数メタデータから自動生成
  するスライダーUI＋等角投影プレビュー。描画はWebGPU
  （深度バッファ、v0.79）、非対応環境ではCanvas 2Dに
  フォールバック。v0.65）。
  ネイティブビルドはランタイムCもビットコードでリンクし
  全体を最適化する（LTO＋internalize、v0.66）：rt_* 境界も
  コンパウンド境界と同じく溶け、未使用ランタイムは落ちる
  （実行ファイル約1/3、布評価約3.4倍、出力バイト一致。
  旧経路は --no-lto）。
- 記述しやすさの実験1〜12を実施（仕様書のみでの新規作成、
  他人のシーンの部分修正、カフェ店内の新規制作、
  複数エージェントの並行制作と統合、新機能を使った既存
  シーンの改修、未踏ドメインの新規制作＝日本庭園、
  造形部品主体の新規制作＝書斎、geometry由来パス込みの
  並行制作2＝玄関＋ダイニング、プロトタイプ束縛を使った
  新規制作＝子供部屋、大量反復シーン＝図書館の書架列、
  field主体の新規制作＝岩場の洞窟入口と結晶の祠、
  アニメーション主体の新規制作＝からくり茶運び人形）。
  記録は EXPERIMENTS.md。
- 規模：言語テスト315ケース全合格＋ツール検証群19本
  （USD 15＋実USD pxr 14 / glTF 11 / OBJ 4 / PLY 6 /
  テクスチャベイク 134 /
  レンダラ 39 / 差分 31 / 干渉CLI 11 / collect 7 /
  プレビュー系 / キャッシュ / Wasm / プレイグラウンド47 /
  材質シェーダ /
  LTO／field加速）。コンパイラ（`dcc/`＋`dcc.py`）約6,600行、
  ツール約11,300行（プレイグラウンドのテンプレートと
  Wasmシム含む）、ランタイムC約11,700行、
  シーンプログラム（lib 32ファイル・examples 75・
  experiments 16）約21,800行、テスト（ケース含む）約15,700行。
  残候補の優先度は DESIGN.md「v1.20時点の残候補」参照。

## 実行方法

```sh
# シーンをビルドして実行
python3 dcc.py run examples/pillars.scene

# 要約表示（総数・形状名ごとの個数・全体バウンディングボックス）
python3 dcc.py run examples/desk_room.scene --summary

# ビルドのみ（実行ファイルは build/ 以下）
python3 dcc.py build examples/hello.scene

# 生成されるLLVM IRを見る
python3 dcc.py emit-ir examples/hello.scene

# テスト（コンパイル→実行→数値アサーション、エラーケース含む）
python3 tests/run_tests.py

# インスタンス配置の上面図SVG
python3 tools/preview.py examples/pillars.scene

# 等角投影の箱プレビュー（PNG/SVG、形状名で色分け）
python3 tools/preview_iso.py examples/chair.scene
python3 tools/preview_iso.py examples/stairs.scene
python3 tools/preview_iso.py examples/spiral_stairs.scene
python3 tools/preview_iso.py examples/landing_stairs.scene
python3 tools/preview_iso.py examples/desk_room.scene --hide roof

# 時間入力のあるシーン（scene(t: f32)）: 時刻指定とフレーム列評価
python3 dcc.py run examples/pendulum.scene --time 1.0
python3 dcc.py run examples/pendulum.scene --frames 96 --dt 0.0416667

# ブラウザプレイグラウンド（v0.65、WebGPU描画 v0.79）:
# 単一HTMLを生成して開く。シーン引数（v0.64）のメタデータから
# スライダー等を自動生成し、変更のたびにブラウザ内でWasm評価
# して等角投影プレビューを描く（WebGPU非対応時はCanvas 2D）。
# 外部リクエストなしで file:// のまま開ける
# 直接参照版は --direct を追加（DESIGN.md「WASM 直接参照 v1」参照）。
python3 tools/wasm/playground.py examples/scene_params.scene
# -> build/scene_params_playground.html（-o で出力先変更可）

# 接続座標系（v0.16）: 階段の出口フレームを床の接続口に合わせる
python3 dcc.py run examples/stairs_connect.scene --summary
python3 tools/render.py examples/stairs_connect.scene --azimuth 200 --elevation 30

# 名前付き引数（v0.18）: chair(seat_w: 0.45, seat_h: 0.45, ...) の形で
# 入力ポート名を指定できる（examples/chair.scene / stairs.scene 参照）
# 名前付きreturn（v0.25）: return (parts: parts, top_y: 2.16); の形で
# 出力ポート名を指定できる（lib/room.scene 参照）

# 部分差し替え（v0.19）＋由来パス（v0.20）: 元シーンを編集せず
# 変換コンパウンドで上書き。家具は room/chairs/chair1 のような
# パスで名指しでき、椅子一式の交換が形状名の列挙なしに書ける
python3 dcc.py run examples/override.scene --summary
python3 tools/render.py examples/override.scene --azimuth 35 --elevation 28
# 椅子8脚の3脚目だけ生成後に差し替え（chair/2 をパスで選択）
python3 dcc.py run examples/chair_circle2.scene --summary
python3 tools/render.py examples/chair_circle2.scene

# 構造的差分（v0.21、剛体グループ対応付け v0.29）: 由来パス＋形状名を
# キーに変更前後を比較。同じ祖先パス配下の過半数が共通の剛体変換
# （回転＋平行移動）で写る場合は moved-group 1行にまとまる。
# 意図した変更だけが出て他が不変か機械的に検証できる（差分あり=終了1）
python3 tools/diff_scenes.py examples/override_base.scene \
  examples/override.scene
python3 tools/diff_scenes.py examples/override_base.scene \
  examples/override.scene --by-name
# 実験2（他人のシーンの部分修正）: 本棚の段数変更＋椅子移動の
# 成果物との差分。変更が意図した2箇所に限定されることを確認できる
python3 tools/diff_scenes.py examples/room.scene \
  experiments/exp_c_room_edit.scene --by-name
# -> moved-group chairs/chair1 count 13 delta 0 0 1 dist 1 ...
# 回転移動の例（椅子をその場で90度回す）
python3 tools/diff_scenes.py examples/room.scene \
  examples/room_chair_rotated.scene
# -> moved-group chairs/chair1 count 13 ... rotation 1.57079637 axis 0 1 0

# 配置フレームと元パラメータの公開（v0.24）: room() が家具ごとの
# 配置フレーム（*_frame）と構築パラメータをポート公開するので、
# 差し替え側はマジックナンバーなしで同じ場所に作り直せる
# （experiments/exp_c_room_edit.scene が実例）

# クランク機構（v0.22）: スライダクランクを閉形式で解き、拘束を
# 全フレームでassert検証。部品は由来パス付き
python3 dcc.py run examples/crank.scene --frames 96 --dt 0.0416667
python3 tools/preview_gif.py examples/crank.scene --frames 96 --dt 0.0416667
python3 tools/render.py examples/crank.scene --time 0.35

# 機械式時計（v0.68）: テンプ2Hz・ガンギ車のステップ送り・
# 輪列実比（香箱8h→二番1h→三番8min→四番1min→ガンギ7.5s）。
# 中心距離・噛み合い位相・針の比60:1:12・ロックを全フレームassert
python3 dcc.py run examples/watch.scene --frames 41 --dt 0.05
python3 tools/render.py examples/watch.scene --time 0.3 \
  --azimuth 14 --elevation 18 --no-ground

# 丸み付き家具（v0.69）: geometry_rounded_box（面数最大
# 12*(2*segments+1)^2、水密）と lib/parts.scene（旋盤脚・
# 饅頭脚・ノブ・取っ手・モールディング・クッション・曲線
# レール）。箱椅子とアームチェアの対比でシルエットの差を見る
python3 tools/render.py examples/rounded_chair.scene \
  --azimuth 32 --elevation 20

# リアルな造形の部屋（v0.70）: lib/furniture.scene の家具一式
# （アームチェア・ラブシート・丸天板テーブル・キャビネット・
# 本棚・フロアランプ）＋布カーテン＋木目床＋モールディング
# 造作で部屋1室。箱版 examples/room.scene と同じ構図で対比。
# 混在検証はベイク前assert＋AABBプロキシ干渉＋全体ベイク
python3 dcc.py run examples/realistic_room.scene --summary
python3 tools/render.py examples/realistic_room.scene \
  --azimuth 33 --elevation 26 --distance 8.2

# 机セット（v0.77）: writing_desk + desk_chair（seat_frame
# 配置）+ desk_lamp + 幅広本棚（本スロット数パラメータ）
python3 tools/render.py examples/desk_set.scene \
  --azimuth 28 --elevation 24 --distance 4.2

# 面数予算（v0.78）: --summary が geometry / 由来パスごとの
# 面数内訳と total_faces を出し、家具 detail パラメータで
# 分割数を一括調整できる（detail 1.0 = 従来予算）
python3 dcc.py run examples/face_budget.scene --summary
python3 tools/render.py examples/face_budget.scene \
  --param detail=0.5

# メッシュ間距離（v0.97）: 家具の隙間と天板上の本の接触判定を
# 正確な表面間距離・交差判定でassert
python3 dcc.py run examples/mesh_gap.scene
python3 tools/render.py examples/mesh_gap.scene

# 干渉チェック（v0.17）: 部屋の家具配置を言語側assert＋CLI走査で診断
python3 dcc.py run examples/room.scene --check-overlap \
  --overlap-ignore floor,wall,rug --overlap-eps 0.03
python3 dcc.py run examples/room_clash.scene --check-overlap \
  --overlap-ignore floor,wall,rug --overlap-eps 0.03
python3 tools/render.py examples/room.scene

# 開口付き壁（v0.36）: lib/wall.scene が窓・入口のセグメント分割を
# 自動計算し、開口フレーム（接続口）を返す。干渉診断のパス粒度
# --overlap-by-path は由来パス接頭辞でグループ化し、部品内接合
# （internal）と別部品間衝突（cross）を区別して報告する
python3 dcc.py run examples/wall.scene --overlap-by-path 2 \
  --overlap-ignore floor
python3 dcc.py run experiments/exp_d_cafe.scene \
  --overlap-by-path 3 --overlap-ignore floor,wall
python3 tools/render.py examples/wall.scene

# 色・材質（v0.37）: instances_one_material / instances_material /
# instances_color で要素に色（線形RGB）・不透明度・粗さを付ける。
# 材質なしは従来通り形状名色。レンダラは透明合成＋粗さ鏡面、
# USDは displayColor/Opacity＋UsdPreviewSurface バインディング
python3 tools/render.py examples/materials.scene

# 発光材質（v0.57）: instances_emissive / geometry_emissive と
# 全面設定の emissive 引数。発光は線形RGBで [0,100] クランプ
# （1超えは強度）。自己発光で、--gi（v0.71）有効時のみ周囲を
# 照らす。レンダラは
# 陰影なし加算、USDは emissiveColor、glTFは emissiveFactor
# （1超えは KHR_materials_emissive_strength）、OBJ/MTLは Ke
# --bloom S（v0.82、既定0）で発光部の滲み（閾値・半径調整可）
python3 tools/render.py examples/emissive.scene --bloom 0.6

# 接地の定型（v0.58）: lib/ground.scene の ground_patch が
# 上面高さ top_y を公開し、grounded(parts, gravel.top_y) で
# 高さを再述せず接地、post は地面に立つ棒（埋め込み可、
# 傾いても最低角が地面下へ出ない）
python3 tools/render.py examples/grounding.scene

# instances の geometry 化（v0.59）: instances_to_geometry で
# 箱部品をメッシュにベイクし、メッシュ部品と1つの geometry に
# マージして検証・出力も一系統に。識別子は面グループ由来パス
# として残る（v0.75）が形状名色は落ちるので、ベイク前に
# 材質カバレッジを assert するのが定型
python3 tools/render.py examples/garden_mesh.scene --no-ground

# geometryの由来パス（v0.75）: 造形家具3点を名前付きでマージし、
# geometry_filter_path で部分選択して bounds・干渉を assert。
# USDは GeomSubset（llvm_dcc_path family）、glTFはプリミティブ
# extras、OBJは g グループに出る
python3 dcc.py run examples/geometry_paths.scene --summary
python3 tools/render.py examples/geometry_paths.scene
python3 tools/preview_iso.py examples/materials.scene
python3 tools/export_usd.py examples/materials.scene

# geometryの材質（v0.38）: geometry_material / geometry_color /
# geometry_emissive で面ごとに色・不透明度・粗さ・発光を付ける。
# 異なる材質のマージは両方
# 保持される。USDは GeomSubset、OBJは兄弟 .mtl に出る
python3 tools/render.py examples/geometry_materials.scene
python3 tools/preview_geometry.py examples/geometry_materials.scene
python3 tools/export_usd.py examples/geometry_materials.scene
python3 tools/export_obj.py examples/geometry_materials.scene

# 材質の問い合わせ（v0.49）: instances_material_count /
# instances_unmaterialed_count（要素）と
# geometry_material_face_count / geometry_unmaterialed_face_count
# （面）でカバレッジを assert できる（ハッシュ色ゼロの主張は
# unmaterialed == 0.0）。実験5カフェに実例あり
python3 dcc.py run experiments/exp_f_cafe2.scene --summary

# 材質の値の問い合わせ（v0.76）: emissive_count /
# transparent_count / max_emissive / min_opacity（geometryは
# 面数版）で「ランプが光る・どれだけ強い」「ガラスだけ
# 透明」を assert できる。実例は examples/emissive.scene と
# examples/materials.scene の assert
python3 dcc.py run examples/emissive.scene

# 意味的注釈（v0.39）: note "key" "text"; / note "対象パス" "key" "text";
# で検証不能な意図（窓側・来客用椅子・店員通路）を機械可読に残す。
# --summary 末尾に再掲され、diff_scenes は注釈変更を報告する
python3 dcc.py run examples/materials.scene --summary

# レイトレーシング・レンダ（v0.15）: 影付き方向光＋半球環境光、決定的
python3 tools/render.py examples/chair.scene
python3 tools/render.py examples/geometry.scene --azimuth 60 --elevation 30

# アニメーションGIFプレビュー（+ 任意でフレームストリップPNG）
python3 tools/preview_gif.py examples/pendulum.scene --strip build/pendulum_strip.png

# USD（USDAテキスト）エクスポート。数値出力を写すビューで、正は数値出力
python3 tools/export_usd.py examples/stairs.scene            # build/stairs.usda
python3 tools/export_usd.py examples/pendulum.scene --frames 96 --dt 0.0416667
# コリジョン（v0.53、オプトイン）: CubeにPhysicsCollisionAPI、
# Meshに両API＋physics:approximation。除外は形状名／由来パス接頭辞
python3 tools/export_usd.py examples/materials.scene --collision --collision-exclude glass

# USDエクスポートの検証（生成USDAと数値出力の一致）
python3 tests/test_export_usd.py

# glTFエクスポート（v0.47）。UE/Unity向けの出口（USDはMaya/UEの
# 共通分母）。既定は単一ファイルGLB、-o *.gltf でJSON+兄弟.bin。
# 由来パスはノード階層、材質はPBR、フレーム列はTRSチャネル＋
# 動くgeometryはモーフターゲットとしてベイクされる
python3 tools/export_gltf.py experiments/exp_d_cafe.scene
python3 tools/export_gltf.py examples/pendulum.scene --frames 96 --dt 0.0416667
python3 tools/export_gltf.py examples/cloth.scene --frames 25 --dt 0.1
# コリジョンはextras規約（llvm_dcc_collision）。素のインポータは
# 無視するので取り込みプラグイン前提。選択意味論はUSDと共通
python3 tools/export_gltf.py examples/materials.scene --collision --collision-exclude glass
python3 tests/test_export_gltf.py
# 実USD実装（pxr）での検証（v0.26）。usd-coreは検証専用venvに閉じ、
# プロジェクトの実行時依存にはしない。レンダリング自体は未実施
~/workspace/venvs/usd/bin/python tests/test_usd_pxr.py

# 状態を持つシミュレーション（v0.11）: fold＋チェックポイントキャッシュ
python3 dcc.py run examples/double_pendulum.scene --time 10 --sim-stats
python3 dcc.py run examples/double_pendulum.scene --frames 192 --dt 0.0416667
python3 tools/preview_gif.py examples/double_pendulum.scene --frames 192 --dt 0.0416667
python3 tests/test_sim_cache.py

# ジオメトリ（v0.12）: メッシュプレビューとOBJ出力、USDはMeshプリム
python3 tools/preview_geometry.py examples/geometry.scene
python3 tools/export_obj.py examples/geometry.scene
python3 tools/export_usd.py examples/geometry.scene
python3 tests/test_export_obj.py
python3 tests/test_preview_geometry.py

# SDF／メタボール（v0.13）: 場の式で書いてメッシュ抽出
python3 tools/preview_geometry.py examples/field.scene -o build/field_mesh.png
python3 tools/export_obj.py examples/field.scene

# IK（v0.14）: 2ボーンの腕とFABRIKチェーンが動く目標を追う
python3 tools/preview_gif.py examples/ik.scene --frames 120 --dt 0.0416667

# 6DOF IK（v0.41）: 先端の位置だけでなく姿勢（向き＋ねじれ）も
# 目標フレームに合わせる。腕（解析）と触手（FABRIK＋手セグメント）
python3 tools/preview_gif.py examples/ik6.scene --frames 120 --dt 0.0416667

# 配列型（v0.27）: 点列プロファイル押し出し／回転体／パス掃引と
# 任意長IKチェーン（セグメント長 f32[]、関節位置 vec3[]）
python3 dcc.py run examples/arrays.scene --summary
python3 tools/render.py examples/arrays.scene

# キーフレーム補間（v0.28）: 姿勢キー（mat4 slerp）・位置キー・
# パラメータキー。範囲外はクランプ、_smooth は smoothstep イージング
python3 dcc.py run examples/keyframes.scene --frames 144 --dt 0.0416667
python3 tools/preview_gif.py examples/keyframes.scene --frames 144

# Catmull-Rom補間（v0.40）: キーで止まらず速度連続でマーカーを巡る
# カート vs _smooth でキーごとに止まるゴースト
python3 dcc.py run examples/catmull_path.scene --frames 144 --dt 0.0416667
python3 tools/preview_gif.py examples/catmull_path.scene --frames 144

# 手続き的ガウシアンスプラッティング（v0.10）: プレビューとPLY出力
python3 tools/preview_splats.py examples/splats.scene  # build/splats_splats.png
python3 tools/export_ply.py examples/splats.scene      # build/splats.ply

# field→splats変換（v0.30）: SDF表面を接平面ディスクで標本化
python3 tools/preview_splats.py examples/field_splats.scene
python3 tools/export_ply.py examples/field_splats.scene
python3 tests/test_export_ply.py
python3 tests/test_preview_splats.py

# スキニング（v0.31）: 2ボーンの腕を線形ブレンドで曲げる。
# ウェイトは密なフラット配列（正規化なし）、ボーン行列は
# バインドポーズからの相対変換。生成支援はアンカー距離減衰
python3 dcc.py run examples/skinning.scene --frames 9 --dt 0.5
python3 tools/render.py examples/skinning.scene --time 2

# IKチェーン＋スキニング統合（v0.32）: 関節位置列からボーン行列を
# 導出（平行移動フレーム、ねじれ制御なし）し触手チューブを追従させる
python3 dcc.py run examples/tentacle.scene --frames 25 --dt 0.25
python3 tools/render.py examples/tentacle.scene --time 1.5 --distance 5.4

# 整数型 i32（v0.34）: 個数・段数・添字を整数で。整数リテラルは
# 文脈で型が決まり（i32位置ではi32、それ以外は従来通りf32）、
# range(i32)はi32変数、range(f32)は従来通りf32変数
python3 dcc.py run examples/int.scene --summary
python3 tools/render.py examples/int.scene

# 布シミュレーション（v0.44〜v0.46、自己衝突 v0.54）:
# 質点＋距離拘束をfoldで解く。摩擦で球上に留まるドレープ、
# 曲げ剛性の比較、折り畳みの自己衝突（thickness）
python3 dcc.py run examples/cloth.scene --frames 121 --dt 0.025
python3 tools/render.py examples/cloth.scene --time 3
python3 tools/render.py examples/cloth_bend.scene --time 3
python3 tools/render.py examples/cloth_fold.scene --time 3

# 区間タイミング共有と2点間円柱（v1.17）: 境界時刻列を
# 1つの値として全チャネルで共有する lib/timing
# （segment_at / segment_u / segment_pulse 系）と、箱
# セグメントの geometry 版 lib/parts の cylinder_between。
# 踏切ゲートの腕・ランプ・支柱が1つの境界列から導出される
python3 dcc.py run examples/timing.scene --frames 65 --dt 0.125
python3 tools/preview_gif.py examples/timing.scene --frames 33 --dt 0.25
python3 tools/render.py examples/timing.scene --time 2.0
```

LLVMツールは `~/workspace/tools/llvm/bin` を使う（環境変数 `LLVM_BIN` で変更可）。
外部ダウンロード・ネットワークは不要。

## 言語の概要

```text
import "../lib/stairs.scene";   // 相対パスimport（ファイル間再利用）

compound place(base: mat4, offset: vec3) -> (m: mat4) {
  return base * mat4_translation(offset);
}

scene {
  let root = place(mat4_identity(), vec3(1.0, 2.0, 3.0));
  let (child) = place(root.m, vec3(0.0, 0.5, 0.0));
  instance "root" root.m;
  instance child;
  output translation_of(child);
  assert "child offset" length(translation_of(child)) > 0.0;
  for i in range(3.0) {
    instance mat4_translation(vec3(i * 2.0, 0.0, 0.0));
  }
}
```

- 型：`f32`, `i32`（v0.34。個数・添字用、暗黙変換なし）,
  `bool`, `vec3`, `mat4`（列優先）、配列 `f32[]` / `i32[]` /
  `vec3[]` / `mat4[]`（v0.27。リテラル・添字・collect構築・
  fold状態）、`instances`
  （形状名＋mat4の不変リスト。コンパウンドが部品集合を値として返せる）、
  `splats`（3Dガウシアンの不変リスト。手続き的に生成・合成できる）、
  `geometry`（インデックス付き三角形メッシュの不変値。生成操作を
  合成して作り、生の頂点列は書かない）、
  `field`（符号付き距離場の不変な式木。CSG・滑らかなブレンド・
  繰り返しで形を書き、field_to_geometry でメッシュ抽出する）、
  `shape`（形状名の値、v0.51。リテラルでのみ構築し、ポートで
  受け渡し・`==` 比較だけができる。文字列型ではない。
  形状ごとの塗り分けは lib/paint.scene の paint_shape）、
  `path`（由来パスの値、v0.52。shape と対称で別型、互いに
  混ざらない。1セグメントのリテラルは文脈が path を期待する
  場合のみ path。パス単位の塗り分けは paint_path）
- `instances_one("leg", m)` で単一、`a + b` でマージ、
  色・材質は `instances_one_material("glass", m, color, opacity,
  roughness[, emissive])` / `instances_material(parts, ...)` /
  `instances_color(parts, color)` /
  `instances_emissive(parts, emissive)`（v0.37、発光 v0.57。
  色・発光は線形RGB、発光は [0,100] で1超えは強度、材質なしは
  形状名色のまま）、
  `mat4 * instances` で全体変換、`collect i in range(n) { ... }` で
  繰り返し配置をマージ、`instances_count(x)` で個数。
  状態遷移は `fold i in range(steps) from 初期状態 as state
  checkpoint 240 { 次状態 }`（v0.11）：状態はコンパウンド出力
  ポートの束で持ち、stepコンパウンドが S(t)→S(t+dt) の純粋関数。
  チェックポイント間隔ごとに状態をキャッシュし、任意時刻の評価や
  フレーム連続評価で開始から再計算しない。配列状態（布の vec3[]
  束など）もキャッシュ対象で（v0.45）、中間値のメモリは fold
  ステップとフレームの世代リセットで有界（`--arena-stats` で
  ピーク表示）
  問い合わせ：`instances_filter(x, "leg")`（形状名で絞った部分集合）、
  `instances_count_shape(x, "leg")`（形状名ごとの個数）、
  `instances_bounds_min/max(x)`（AABBの両コーナー。生成形状そのもの
  から寸法・高さを検証できる）
- 組み込み（全224本の一覧と署名は SPEC.md「組み込み関数」）：
  vec3/dot/cross/length/normalize、mat4_identity/translation/scale/
  rotation_x/y/z/basis/look_at/facing/align/transpose/inverse、
  transform_point/dir、translation_of、
  sin/cos/tan/asin/acos/atan2/pow/sqrt/abs/min/max/clamp/lerp/
  mod/floor/ceil/round、hash01/noise_f32（決定的ハッシュと
  値ノイズ、プロシージャルマテリアルのばらつき源、v0.62）、
  定数 pi/tau、
  instances_empty/merge/transform/count/filter/count_shape/bounds_min/bounds_max/
  one_material/material/color/emissive（色・不透明度・粗さ・発光、
  v0.37/v0.57）、
  material_count/unmaterialed_count（材質カバレッジ、v0.49）、
  emissive_count/transparent_count/max_emissive/min_opacity
  （材質の値の集計、v0.76）、
  to_geometry（箱部品のメッシュ化、v0.59）、
  overlap/penetration/overlap_depth（部品ペアAABB干渉、接触は除く）、
  splats_empty/one/merge/transform/count/bounds_min/bounds_max
  （`splats_one(pos, scale, rot, opacity, color)`、出力は `splats` 文）、
  geometry_empty/merge/transform/weld/vertex_count/face_count/
  bounds_min/bounds_max/volume/closed/material/color/emissive
  （面ごとの色・不透明度・粗さ・発光、v0.38/v0.57）、
  material_face_count/unmaterialed_face_count（v0.49）、
  emissive_face_count/transparent_face_count/max_emissive/
  min_opacity（v0.76）と生成操作
  geometry_box/rounded_box（丸み付き箱、v0.69）/sphere/cylinder/
  lathe_band/disc/torus/helix_tube/
  extrude_polygon/extrude_star（出力は `geometry "名前" 式;` 文。
  回転体はプロファイル式を collect で帯に積み、weld で溶接）、
  field_empty/merge/transform/sphere/box/torus/capsule/cylinder/
  plane/union/intersect/subtract/smooth_union/smooth_subtract/
  smooth_intersect/offset/repeat/twist/bend/mirror/eval/gradient/
  to_geometry/to_splats（`+` と collect マージは union。
  抽出範囲と解像度 cells は明示引数）、
  keyframe_f32/vec3/mat4（+ `_smooth` / `_catmull`、v0.28/v0.40）、
  geometry_skin/skin_weights（v0.31）、geometry_grid（v0.44）、
  array_len / array_empty_*（v0.27）
- `assert "ラベル" 式;` と書くと出力に行番号ではなくラベルが出て、
  f32比較の失敗時には両辺の値が表示される
- コンパウンド内に `require "ラベル" bool式;`（v0.43）と書くと
  入力の前提条件（段数>=1、寸法>0、パラメータ間の制約）になる。
  成立時は無音で正常系出力は変わらず、違反時はコンパウンド名・
  ラベル・両辺の値付きで `require FAIL ...` が箇所ごとに1行出て
  終了コードが非ゼロになる。妥当性をデータとして返して回復
  したい場合は `valid` 出力ポート（lib/wall.scene）を使う
- `note "key" "text";` / `note "対象パス" "key" "text";`（v0.39）で
  検証不能な制作意図を機械可読に残せる。評価には影響せず、
  `note` 行として出力され `--summary` に再掲、構造的差分では
  note-added/removed/changed として報告される
- `import "相対パス";` で他ファイルのコンパウンドを再利用できる
  （ライブラリは `lib/` 以下。循環import・名前衝突はエラー）
- 時間は `scene(t: f32)` と明示的な入力で受ける（暗黙のグローバル
  クロックは無い）。コンパウンドへは通常のf32引数として渡す。
  静的シーンは従来通り `scene { ... }`
- 出力は機械可読な行形式（`instance [name] <16 floats>` 等）で、
  数値アサーションで検証できる。フレーム列評価では
  `frame <i> t=<t>` 行が各フレームの前に出る
- 実例：`examples/ik.scene`（2ボーンの腕と6セグメントの
  触手チェーンが動く目標を追うIKアニメーション。到達誤差・
  関節制限・決定性を assert）、
  `examples/ik6.scene`（6DOF IK。腕と触手の先端姿勢が動く
  目標フレームに追従し、位置誤差・角度誤差・関節制限を
  assert）、
  `examples/field.scene`（メタボール生物3種・繰り返し
  格子ブロック・CSG穴あきブロック。場の式で書き、抽出メッシュの
  閉判定・体積・bounds と距離値を assert）、
  `examples/geometry.scene`（回転体の花瓶3種・螺旋手すり
  チューブ・星型押し出しの塔・球と台座・トーラス。個数公式・
  bounds・閉判定・体積を assert、OBJ/USD Mesh へ出せる）、
  `examples/double_pendulum.scene`（二重振り子の数値積分。
  初期値が0.001違う2基のカオス的発散、エネルギー保存と決定性を
  assert）、
  `examples/cloth.scene`（布シミュレーション v0.44。格子質点＋
  距離拘束を Verlet＋Jacobi 射影で解く fold。上辺ピン留め
  カーテンの揺れと、摩擦で球上に留まるドレープ（v0.46）、
  ピン不動・伸び・貫入なし・静定を assert。checkpoint 60 で
  フレーム列も新しいステップだけ積分する v0.45）、
  `examples/cloth_bend.scene`（曲げ剛性 bend=0/1 のドレープ
  比較 v0.46。硬い布は球に沿わず橋渡しして縁が高い）、
  `examples/cloth_fold.scene`（折り畳んだ布の自己衝突
  v0.54。thickness=0 は層がすり抜けて一致し、0.02 は
  二層スタックとして静定する比較）、
  `examples/cloth_wind.scene`（布の風と自己摩擦 v0.81。
  静止空気のカーテンは平面に静定し、風＋突風の
  カーテンは膨らんで揺れ続ける比較）、
  `examples/cloth_loop.scene`（布の周期定常状態 v1.18。
  2秒ループのカーテン、warmup 3周期で seam 約0.9mmを
  assert）、`examples/splats.scene`（色勾配球・木・雲・暖色球の
  手続き的ガウシアン。プレビューPNGと3DGS形式PLYへ出せる）、
  `examples/pendulum.scene`（振り子列の波。時間入力と
  アニメーションGIF）、
  `examples/landing_stairs.scene`（踊り場付きL字・折り返し階段。
  直線階段コンパウンドの階層合成）、
  `examples/spiral_stairs.scene`（段数・全高・半径・総回転角
  パラメータの螺旋階段とバリエーション、右回り/左回り含む）、
  `examples/stairs.scene`（段数・全高パラメータの階段と
  バリエーション、目標蹴上げから段数を導出する版付き）、
  `examples/chair_circle3.scene`（円形配置の椅子8脚を
  chairs/chair1..chair8 と名付け、chair3 だけ背もたれを
  差し替える番号付き由来パス v0.55 の実例。chair_circle2 の
  chair/0 形式と同じ配置）、
  `examples/chair.scene`（パラメータ付き椅子とバリエーション）、
  `examples/desk_room.scene`（机→部屋→建物の3階層）、
  `examples/desk_room_old.scene`（旧方式との比較用）

## 構成

- `dcc/` — コンパイラ（lexer / parser / checker / codegen）
- `dcc.py` — ドライバ（IR生成→ランタイムビットコードと
  llvm-link→internalize+opt→llc→clang、ビルドキャッシュ付き。
  --no-lto で旧経路）
- `runtime/runtime.c` — 実行時出力
- `lib/` — 共通部品ライブラリ（segment / stairs / spiral_stairs /
  landing_stairs / chair / desk / room / wall / mechanism /
  pendulum / splats / double_pendulum / geometry / field / ik /
  skinning / cloth / paint / ground / fractal / procedural /
  parts / furniture / gear / watch / timing / joint /
  exp4_counter / exp4_table_set / exp8_entry / exp8_dining）。
  importして使う
- `examples/` — サンプルシーン（lib/ の部品を合成する側）
- `experiments/` — 記述しやすさ実験1〜12の成果物（本棚と椅子への
  追加、他人のシーンの部分修正、カフェ店内の新規制作、
  並行制作した部品の統合ベーカリー、改修版カフェ、日本庭園、書斎、
  並行制作2の統合＝玄関＋ダイニング、子供部屋、図書館の書架列、
  岩場の洞窟入口と結晶の祠、からくり茶運び人形）
- `tests/` — テストハーネスとケース
- `tools/preview.py` — SVGプレビュー（上面図）
- `tools/preview_iso.py` — 等角投影プレビュー（PNGはZバッファ、SVGは画家アルゴリズム。instanced要素はプロトタイプ実体を展開、v1.14）
- `tools/render.py` — 自前の軽量レイトレーサ（instances＋geometry、
  影付き方向光・半球環境光・Blinn-Phong、適応的2x2スーパーサンプリング、
  決定的出力。splatsは対象外）
- `tools/preview_gif.py` — フレーム列評価のアニメーションGIFプレビュー
- `tools/diff_scenes.py` — 構造的差分（由来パス＋形状名キー、
  剛体グループ移動・材質変更・注釈変更・プロトタイプ定義／束縛変更の検出。v0.21/v1.14）
- `tools/export_usd.py` — USD（USDAテキスト）エクスポート
  （形状名グループ＋部品ごとのXform/Cube、geometry値はMeshプリム、
  フレーム列はtimeSamples）
- `tools/export_gltf.py` — glTF 2.0（GLB／.gltf+.bin）エクスポート
  （由来パス＝ノード階層、箱メッシュ共有、PBR材質、
  フレーム列はTRSチャネル＋モーフターゲット。UE/Unity向け、v0.47）
- `tools/preview_splats.py` — ガウシアンの等角投影プレビュー
  （共分散の楕円投影＋深度ソート＋アルファブレンド）
- `tools/preview_geometry.py` — メッシュの等角投影プレビュー
  （フラットシェーディング＋Zバッファ、名前で色分け。instancedも展開、v1.14）
- `tools/export_obj.py` — OBJエクスポート
  （グループ＋頂点平均スムース法線）
- `tools/bench.py` — 性能計測（コンパイル内訳・実行・RSS・
  出力サイズ・collectスケーリング。v0.33）
- `tools/lto_experiment.py` — LTO経路の比較計測（現行／
  runtime-o2／lto／lto-internalize。v0.66で既定採用）
- `tools/export_ply.py` — 3DGS形式PLYエクスポート
  （logit opacity / log scale / SH DC色 / クォータニオン回転）
- `tools/wasm/` — Wasm評価（freestanding wasm32モジュール化、
  最小libcシム、Nodeホスト。v0.63）と単一HTMLブラウザ
  プレイグラウンド生成（`playground.py`＋テンプレート。
  パラメータUIはモジュールのメタデータから生成。v0.65、
  描画はWebGPU＋Canvas 2Dフォールバック。v0.79）
- `build/` — 生成物（キャッシュ含む）

## 開発の約束

- バージョン履歴はこのリポジトリのGitに残す。マイルストーンごとにコミットし、`vX.Y` タグを付ける。
- `build/`（生成物・キャッシュ）はGit管理外。

内蔵レンダラーでは `--flat-path PATH`（複数指定可）で、由来パスとその子の面をフラットに描画できます。フラット面の法線は隣接するスムーズ面の平均から除外されます。メッシュの接続と書き出しデータは変わりません。

例: `python3 tools/render.py examples/gear_single.scene --flat-path flat`
