# llvm-dcc 言語仕様（著者向け）

シーンプログラムを書くために必要な情報だけをまとめた仕様書。
開発経緯・設計理由は DESIGN.md / CHANGES.md（著者は読まなくてよい）。

## 概要

- ファイルは `.scene` テキスト。`import` と `compound` 定義の列の後に
  `scene` ブロックをちょうど1つ置く（ライブラリファイルは scene なし）。
- **コンパウンド**は型付き入出力ポートを持つ純粋関数。部品集合は
  副作用で発行せず、`instances` 型の値として返す。
- **scene** は配線と出力の場：let束縛、`instance` / `splats` /
  `geometry` 文（出力）、`output`（数値出力）、`assert`（検証）、
  `note`（意味的注釈）、`for` ループ。
- 座標系：Y-up、右手系。長さの単位はメートル、角度はラジアン
  （慣習として固定。USD/glTF 出口もメートル前提。単位は型では
  区別しない——寸法の妥当範囲は require で守る）。
  角度はラジアン。部品は「単位箱をトランスフォームでスケールしたもの」
  として扱う（形状名＋mat4）。**単位箱は中心原点で各軸 -0.5〜0.5**。
  つまり `mat4_translation(c) * mat4_scale(vec3(w, h, d))` は
  中心 c・寸法 w×h×d の箱になる。mat4 は列優先。
- 数値は f32 と i32（v0.34）。寸法・角度は f32、個数・段数・添字は
  i32 で書ける。整数形式リテラル（`4`）は文脈で型が決まる：
  i32 が期待される位置（i32 ポートの引数・return、i32 との演算、
  配列の添字、range の回数、if の枝、配列要素）では i32、
  それ以外（注釈なし let 束縛など）では従来通り f32。
  個数に名前を付けたいときは型注釈付き let（v1.33）
  `let cols: i32 = 9;` で期待型を与える。`4.0` は常に f32。
  i32 と f32 の暗黙変換は無く、`i32(x)` / `f32(x)` で明示変換する。

## 構文

```text
program    := (import | compound)* scene?
import     := 'import' STRING ';'        // パスはこのファイル基準の相対パス
compound   := 'compound' IDENT '(' ports? ')' '->' '(' ports? ')' '{' stmt* '}'
ports      := IDENT ':' type (',' IDENT ':' type)*
type       := 'f32' | 'i32' | 'bool' | 'vec3' | 'mat4' | 'frame'
              | 'quat' | 'instances' | 'splats' | 'geometry' | 'field'
              | 'shape' | 'path' | 'prototypes'
              | ('f32' | 'i32' | 'vec3' | 'mat4' | 'quat') '[]'
              // 配列型（v0.27、quat 要素は v1.16）
scene      := 'scene' ('(' scene_params? ')')? '{' scene_stmt* '}'
scene_params := scene_param (',' scene_param)*
scene_param  := IDENT ':' 'f32'
              // 先頭のみ・既定値なし：評価時刻（明示的な入力、v0.6）
              | IDENT ':' ('f32'|'i32'|'bool'|'vec3') '=' literal
                ('in' '[' NUMBER ',' NUMBER ']')?
              // 型付きホスト入力（v0.64、下記「シーン引数」）。
              // リテラル既定値は必須、範囲は f32/i32 のみ任意。
              // 静的シーンはパラメータ列ごと省略
stmt       := 'let' IDENT (':' type)? '=' expr ';'
                // 型注釈付き let（v1.33、下記）。単名のみ
              | 'let' '(' IDENT (',' IDENT)* ')' '=' expr ';'   // 分解束縛
              | 'require' STRING? expr ';'   // 前提条件（v0.43、下記）
              | 'return' expr ';'
              | 'return' '(' ret (',' ret)* ')' ';'
ret        := expr | IDENT ':' expr
              // 名前付きreturn（v0.25）：コンパウンド出力ポート名で束縛。
              // 位置値は先に置き、ポート宣言順に埋まる
scene_stmt := 'let' ... ';'（分解束縛も可）
              | 'instance' STRING? expr ';'
              | 'instanced' expr 'with' expr ';'
                                // 共有表現出力（v0.98、下記）
              | 'splats' expr ';'
              | 'geometry' STRING? expr ';'   // メッシュ出力（名前は任意）
              | 'output' expr ';'
              | 'assert' STRING? expr ';'   // 任意のラベル文字列
              | 'note' STRING STRING ';'          // key, text（v0.39）
              | 'note' STRING STRING STRING ';'   // target, key, text
              | 'for' IDENT 'in' 'range' '(' expr ')' '{' scene_stmt* '}'
expr       := or_expr
              // 演算子優先順位: || < && < == != < < <= > >= < + - < * / % < 単項 - !
              // 後置: '.' IDENT（ポート参照・vec3成分）、
              //       '[' expr ']'（配列の添字 a[i]、v0.27）
primary    := NUMBER | 'true' | 'false'
              | IDENT ('(' args? ')')?
args       := arg (',' arg)*
arg        := expr | IDENT ':' expr
              // 名前付き引数（v0.18）：コンパウンド入力ポート名で束縛。
              // 位置引数は先に置き、ポート宣言順に埋まる
              | '(' expr ')'
              | 'if' expr '{' expr '}' 'else' '{' expr '}'
              | 'collect' IDENT 'in' 'range' '(' expr ')' '{' block_body '}'
              | 'fold' IDENT 'in' 'range' '(' expr ')' 'from' expr
                'as' IDENT ('checkpoint' NUMBER)? '{' block_body '}'
              | '{' block_body '}'
              | '[' (expr (',' expr)* ','?)? ']'
                // 配列リテラル（v0.27）。[] はエラー（要素型が
                // 推論できない。空配列は array_empty_f32() 等）
              | STRING   // 形状リテラル：型 shape（v0.51、下記）。
                         // '/' を含むと由来パスリテラル：型 path
                         // （v0.52）。1セグメントは文脈が path を
                         // 期待する場合のみ path
block_body := ('let' ... ';')* expr      // 最後に式（セミコロンなし）
```

コメントは `//` 行コメント。

### 規則

- **シャドウイング禁止と逐次再束縛（v1.03）**：入れ子ブロック
  （裸ブロック・for 本体・collect / fold 本体）から外側の名前を
  let で再束縛できない（エラー）。collect / for / fold 変数も
  既存の名前と衝突できない。例外は**同一ブロック内での同型の
  逐次再束縛**で、そのブロックで定義された名前（入力ポート・
  シーン引数を含む）は、型が変わらない限り後の let で束縛し
  直せる。右辺は前の値を読める。塗りチェーンや束縛表の構築は
  この形で書く（1行1変換。入れ子や `painted2` のような番号
  付き名前は不要）：

  ```text
  let parts = paint_shape(parts, "leg", walnut, 1.0, 0.35).parts;
  let parts = paint_shape(parts, "seat", walnut, 1.0, 0.35).parts;
  let table = prototypes_empty();
  let table = prototypes_bind(table, "leg", turned);
  let table = prototypes_bind(table, "seat", cushion);
  ```

  型が変わる再束縛はエラー（名前はブロックを通じて1種類の値を
  指す。別の値には別名を付けること）。右辺のリテラルは名前が
  既に指す型で型付けされる（i32 の名前への `let i = 4;` は
  i32 のまま）。分割束縛 `let (a, b) = ...;` の名前も同じ規則。
- **型注釈付き let（v1.33）**：`let cols: i32 = 9;` のように
  名前に型を注釈できる。注釈は右辺の期待型になり、ポートと
  同じ文脈型付けが働く（整数リテラルは i32、配列要素も同様）。
  注釈なし let には期待型が無いので `let cols = 9;` は f32 に
  なり、個数を名前で range や `%` に渡せなかった（実験13の
  摩擦）。暗黙変換はしない：`let n: i32 = 1.5;` はエラー
  （`i32(1.5)` と明示する）。再束縛への注釈は既存の型と
  一致必須。分割束縛には注釈を付けられない（ポート型が
  既に決めている）。注釈は必須ではない——型が右辺から
  読める通常の let は従来通り注釈なしで書く。
- **if の枝は式のみ**：`if c { expr } else { expr }` の枝の中に
  `let` は書けない（block_body を持つのは collect / fold と
  裸ブロック `{ let x = ...; expr }` だけ）。枝で中間値が要る
  ときは裸ブロックを枝に置く：`if c { { let x = f(); g(x) } }
  else { ... }`。
- **名前付き引数（v0.18）**：コンパウンド呼び出しでは
  `chair(seat_w: 0.45, seat_h: 0.45, ...)` のように入力ポート名で
  引数を指定できる。順序は自由。位置引数との混在は「位置引数が先、
  名前付きが後」だけ許し（位置引数はポート宣言順に埋まる）、
  名前付きの後の位置引数はエラー。全入力ポートの指定が必須で、
  デフォルト値は無い（省略は不足ポート名を列挙してエラー）。
  未知のポート名は近い候補（did you mean）とポート一覧付き、
  重複指定（位置引数との衝突含む）もエラー。組み込み関数には
  ポート名が無いため名前付き引数は使えない（位置引数のみ）。
- **名前付きreturn（v0.25）**：コンパウンドの return では
  `return (parts: parts, top_y: 2.16);` のように出力ポート名で
  値を指定できる（名前付き引数の鏡像）。順序は自由。位置値との
  混在は「位置値が先、名前付きが後」だけ許し、名前付きの後の
  位置値はエラー。全出力ポートの指定が必須で、デフォルト値は
  無い（省略は不足ポート名を列挙してエラー）。未知のポート名は
  近い候補（did you mean）とポート一覧付き、重複指定（位置値との
  衝突含む）もエラー。単一ポートでも `return (parts: parts);`
  と書ける（括弧なしの `return parts: parts;` は書けない）。
- コンパウンド呼び出しは DAG 必須（再帰・相互再帰はエラー）。
- コンパウンド名は組み込み関数名と衝突できない。
- import は DAG 必須（循環はチェーン付きエラー）。ダイヤモンド import は
  1回だけ読み込む。名前空間は全ファイル共通のフラットな1つで、
  同名コンパウンドが2ファイルにあると両ファイル名付きエラー。
  import 先がさらに import したファイルのコンパウンドも、同じ
  フラット名前空間で直接呼べる（推移的 import）。
  import 先ファイルに scene があるとエラー。
- コンパウンド本体は let / require / return のみ（instance / output /
  assert / note / for は scene 専用）。return は本体の最後に1つ置くのが通常形
  （出力ポートが複数なら `return (a, b);`、単一なら `return a;`。
  タプルは出力ポート宣言順の位置対応。名前付きreturn
  （v0.25）ではポート名で束縛でき、順序は自由）。
- if 式は両枝必須で、両枝の型が一致すること。条件は bool。
  instances を返す if や、else 側への if の入れ子も書ける
  （形状名の振り分け等に使える）。
- `collect i in range(n) { ... }`：i は 0 から 1 刻み、i < n の間
  繰り返す。n が i32 なら i も i32（`range(8)`、`range(steps)`）、
  n が f32 なら i も f32（`range(8.0)`。角度計算など従来の書き方）。
  本体が instances / splats / geometry / field 型なら結果は
  全反復分のマージで型は本体の型（field のマージは union）。
  本体が f32 / i32 / vec3 / mat4 型なら結果は各反復の値を順に
  並べた配列（v0.27）。let束縛を前置できる。
  n が f32 で非整数なら切り上げ回数になる（n=2.5 なら i=0,1,2 の3回）。
  n<=0 なら空集合。collect の入れ子も書ける（行×列の配置など）。
  蓄積は償却appendで線形時間（v0.33。数万要素の平坦なcollectも可）。
  大量生成は `+` 連鎖ではなく collect で書くこと。
- コンパウンド引数の妥当性は `require` 文で書く（v0.43、下記
  「パラメータ妥当範囲の検証」）。
- `for i in range(n) { ... }` は scene 専用文で、本体に scene 文を書く。
- `fold i in range(n) from 初期値 as state { 次の値 }`：状態遷移の
  畳み込み（v0.11）。本体は現在の状態 `state` とステップ番号 `i`
  から次の状態を返す式（let束縛を前置できる）で、型は初期値と
  同じでなければならない。状態の束はコンパウンドの出力ポートで
  表す（初期状態用とstep用で別コンパウンドでも、出力ポートの
  名前・型・順序が一致すればよい）。`collect` が「各反復の値を
  マージする写像」なのに対し、fold は「状態を次へ渡す遷移」。
  n の意味論は collect と同じ（i < n の間、f32 の非整数は
  切り上げ回数、i32 なら i も i32）。
  `checkpoint K`（K は正の整数ステップ数）を付けると、K ステップ
  ごとに状態がランタイムのチェックポイントキャッシュに保存され、
  同じ初期状態・パラメータでより大きい n を評価するとき、最も
  近いキャッシュ状態から再開して残りだけ計算する。キャッシュ
  できる状態と、本体が捕捉するパラメータは数値型とその配列
  （f32/i32/bool/vec3/mat4/quat、f32[]/i32[]/vec3[]/mat4[]/
  quat[] とその束。配列は v0.45 から、quat[] は v1.16）で、
  instances/splats/geometry/field は
  含まない。初期配列・捕捉配列は長さと内容がそのままキャッシュ
  キーに入る。状態配列の長さが初期状態と違ってもよい（履歴を
  貯める scan 形の成長も再開できる）。結果はキャッシュの有無で
  ビット単位まで一致する。
  メモリ面では、数値・配列・その束を状態にする fold はステップ
  ごとに中間値の世代をリセットし（状態は直列化コピーで次の
  ステップへ渡る）、フレーム列評価でもフレームごとにリセット
  されるため、ステップ数・フレーム数に対して中間値のメモリは
  有界（v0.45。`--arena-stats` でピークを stderr に表示）。
  instances 等を状態にする fold の中間値はフレーム終了まで
  残る。

### 型と演算

| 型 | 意味 |
|---|---|
| `f32` | 浮動小数点数（寸法・角度） |
| `i32` | 32ビット符号付き整数（個数・段数・添字。v0.34） |
| `bool` | `true` / `false` |
| `vec3` | 3成分ベクトル。成分は `.x` `.y` `.z` |
| `mat4` | 4x4行列（列優先）。一般のトランスフォーム（スケール・シア可） |
| `frame` | 剛体接続フレーム（v0.60）。原点＋正規直交軸（+Z 正面・+Y 上）。`mat4` とは別型で暗黙には混ざらない |
| `quat` | 単位クォータニオン（v1.04）。回転だけの値（平行移動・スケールなし）。成分は `.x` `.y` `.z` `.w`。構築で単位が保証され、成分を直接書く構築子は無い |
| `instances` | 形状名＋mat4 の不変リスト（部品集合） |
| `splats` | 3Dガウシアン（位置・共分散・不透明度・色）の不変リスト |
| `geometry` | インデックス付き三角形メッシュの不変値（頂点位置＋面。法線は保持せず導出） |
| `field` | 符号付き距離場の不変な式木（点→距離。内部で負）。抽出して geometry になる |
| `shape` | 形状名の値（v0.51）。文字列リテラルでのみ構築し、受け渡しと比較だけができる |
| `path` | 由来パスの値（v0.52）。同上。`shape` とは別型で、互いに混ざらない |
| `prototypes` | 形状名→geometry の束縛表の不変値（v0.94）。`instances_to_geometry(parts, table)` で適用する |
| `f32[]` / `i32[]` / `vec3[]` / `mat4[]` / `quat[]` | 数値・ベクトル・行列・回転の不変リスト（v0.27、quat 要素は v1.16）。要素型はこの5つだけ |

演算子（これ以外は無い）：

- `f32`: `+ - * /`、比較 `< <= > >= == !=`、単項 `-`
- `i32`: `+ - * / %`、比較 `< <= > >= == !=`、単項 `-`。
  `/` は 0 方向切り捨て、`%` は剰余（符号は被除数に従う。
  f32 の剰余は `mod(a, b)`）。ゼロ除算（`/` `%` とも）は
  実行時エラー。オーバーフローは 2 の補数でラップする
  （決定的。`-2147483648 / -1` もラップして `-2147483648`）。
  i32 と f32 の混合演算は型エラー（`f32(x)` / `i32(x)` で変換）
- `bool`: `&& || == !=`、単項 `!`
- `vec3`: `+ -`（vec3同士）、`*`（f32とのスカラー倍、順序どちらでも）、
  `/`（f32で割る）、単項 `-`
- `mat4`: `*`（合成。`A * B` は B を先に適用してから A）、
  `mat4 * vec3`（点として変換）
- `frame`: `*`（フレーム同士の合成）、`frame * vec3`（点として
  変換）、`frame * instances` 等（集合の配置）。`frame * mat4` /
  `mat4 * frame` は型エラー（変換は `frame_of` / `mat4_of` で明示）
- `quat`: `*`（回転の合成。`a * b` は b を先に適用してから a、
  mat4 と同じ順序）、`quat * vec3`（方向の回転）。`==` / `!=` と
  単項 `-` は無い（q と -q は同じ回転なので成分比較も否定も
  意味を持たない。回転同士の近さは
  `length(quat_log(quat_inverse(a) * b))` の角度で測る）
- `instances`: `+`（マージ＝連結）、`mat4 * instances`（全体変換）
- `splats`: `+`（マージ＝連結）、`mat4 * splats`（全体変換。
  位置は点として、共分散は Σ' = A Σ A^T で正確に変換される）
- `geometry`: `+`（マージ＝連結。溶接はしない）、
  `mat4 * geometry`（全体変換。鏡像変換では面の巻き方向が
  自動反転し外向きが保たれる）
- `field`: `+`（union＝距離の min）、`mat4 * field`（ドメイン変換）
- 配列: `+`（連結。要素型が同じ場合のみ）、`a[i]`（添字）
- `shape` / `path`: `== !=` のみ（名前の一致）。連結等の文字列操作は無い
- `prototypes`: 演算子は無い。構築は `prototypes_empty` /
  `prototypes_bind`、適用は `instances_to_geometry(parts, table)`

定数：`pi`、`tau`（f32）。

コンパウンド呼び出しは出力ポートの構造体を返す。取り出しは
`result.port` か分解束縛 `let (a, b) = f(...);`。
構造体そのものは演算・instance・output の対象にできない
（ポートを選ぶこと）。

### 形状名の値 shape（v0.51）と由来パスの値 path（v0.52）

形状名と由来パスは値として扱える。式の位置の文字列リテラルは、
1セグメントなら型 `shape`、`/` でセグメントをつないだ形なら
型 `path` の値で、let 束縛・コンパウンドの入力／出力ポート・
if での選択・`==` / `!=` での比較ができる。形状名を受ける
組み込み（`instances_one` / `instances_one_material` /
`instances_filter` / `instances_without` / `instances_rename` /
`instances_count_shape`）はリテラルの代わりに shape 値を、
パスを受ける組み込み（`instances_prefix` /
`instances_filter_path` / `instances_without_path` /
`instances_count_path`）はリテラルの代わりに path 値を
受けられる。リテラル直書きの既存コードはそのまま動く。

1セグメントのリテラル（`"row"` 等）は曖昧なので、文脈が
`path` を期待する場合（path ポートへの引数・return、パスを
受ける組み込みの引数）に限って path になり、それ以外では
shape になる。整数リテラルの文脈型付け（v0.34）と同じ規約。
if の片枝が path・もう片枝が1セグメントリテラルの場合と、
path 値との `==` / `!=` 比較でも、リテラルは path に寄る。
let で束縛した1セグメント名は shape なので、path として
渡したい場合はリテラルを直接書くか、複数セグメントで書く。

```text
compound paint_shape(parts: instances, name: shape, color: vec3,
                     opacity: f32, roughness: f32)
    -> (parts: instances) {
  return instances_without(parts, name)
    + instances_material(instances_filter(parts, name),
                         color, opacity, roughness);
}
let leg = "leg";
let painted = paint_shape(parts, leg, walnut, 1.0, 0.35).parts;
assert "picked" (if warm { "seat" } else { "back_slat" }) == "seat";
output leg;   // output shape leg

compound paint_path(parts: instances, path: path, color: vec3,
                    opacity: f32, roughness: f32)
    -> (parts: instances) {
  return instances_without_path(parts, path)
    + instances_material(instances_filter_path(parts, path),
                         color, opacity, roughness);
}
let row0 = "row/0";
let painted_row = paint_path(shelf, row0, red, 1.0, 0.8).parts;
let all_rows = paint_path(shelf, "row", red, 1.0, 0.8).parts;
output row0;  // output path row/0
```

これは文字列型ではない：

- 構築はリテラルのみ。文字規則は由来パスと同じ（セグメントは
  英数字・`_`・`.`・`-`、空白・空セグメント禁止。shape は
  1セグメントのみ）で、違反はコンパイルエラー。
- 文字列操作（連結・部分文字列・長さ・数値化）は無い。
  演算は `==` / `!=` だけ。`shape[]` / `path[]` も無い
  （collect の本体や配列リテラルには入れられない。表引きは
  if の連鎖で書く）。パスの連結も無いので、番号付きパスは
  `instances_prefix(parts, "chair", i)` の番号セグメント形か、
  `instances_prefix_numbered(parts, "chairs/chair", i + 1.0)` の
  番号付き命名形（v0.55）で作る（計算でパスを組み立てる
  手段は無い）。
- `shape` と `path` は別型で混ざらない。shape 値を path
  ポートやパスを受ける組み込みに渡す（逆も）のはコンパイル
  エラーで、「一致しないだけの空振り」にはならない。
  note の対象・キーと assert ラベルは従来通りリテラルのみの
  コンパイル時シンボル。
- fold の状態・捕捉パラメータにはできるが、checkpoint
  キャッシュの対象外（数値・配列・その束のみ）。

動機は実験5の残摩擦：形状ごとの塗り分け定型
（without＋filter 連鎖）を1つのヘルパーに畳めず、6コンパウンド
分・約185行増えた。`lib/paint.scene` の `paint_shape` /
`tint_shape` がそのヘルパーで、実験5カフェの塗り分け39箇所を
これに置き換えると塗り分け部161行→83行、数値出力は
バイト一致した（実測、v0.51）。実例は
`examples/shape_values.scene`。v0.52 で同じ形を由来パスにも
広げ、`paint_path` / `tint_path` が実験5で手書きのまま
残っていた棚の行塗り分け（without_path＋filter_path 連鎖）を
畳めるようになった。実例は `examples/path_values.scene`。

### 配列（v0.27）

プロファイル点列・任意長チェーン・曲線の制御点・履歴（scan）・
キー姿勢列のための最小形。要素型は `f32` / `i32` / `vec3` /
`mat4` / `quat`（v1.16）のみで、型表記は
`f32[]` のように後置する（ポート宣言で使う）。値は他の集合型と
同じく不変で、コンパウンドの入出力ポートに使える。

- リテラル：`[1.0, 2.0, 3.0]`（末尾カンマ可）。要素は全て同じ型。
  空リテラル `[]` は要素型が推論できないためエラー。空配列は
  `array_empty_f32()` / `array_empty_i32()` / `array_empty_vec3()` /
  `array_empty_mat4()` / `array_empty_quat()`
  （`instances_empty()` と同じ流儀）。
  整数リテラルだけの `[1, 2, 3]` は文脈が無ければ f32[] で、
  i32[] ポートに渡す・i32 要素と混ぜる場合は i32[] になる。
- 長さ：`array_len(a)`（f32）。
- 添字：`a[i]`。i が i32 なら正確な添字、f32 なら
  **最も近い整数に丸めて**から使う。どちらも
  `[0, array_len(a))` の範囲でなければならない。範囲外は
  実行時エラー（stderr にメッセージ、非ゼロ終了）で、黙って
  クランプはしない（間違った添字がそれらしいシーンを静かに
  生まないため）。
- 連結：`a + b`（要素型が同じ場合）。末尾追加は `a + [x]`。
- 構築：`collect i in range(n) { 式 }` の本体が
  f32/i32/vec3/mat4/quat なら配列になる。走査は添字経由（`collect` / `fold` / `for` の
  i と `array_len`）で書く。for-each 構文は無い（添字が要る場面
  ——隣接要素の参照など——が多く、2つの走査形を持つ理由が
  まだ無いため）。
- fold の状態にできる（履歴を貯める scan 形）。checkpoint
  キャッシュの対象にもなる（v0.45。長さが変わる scan も再開
  可能。捕捉パラメータとしての配列もキーに入る）。
- `output` / `instance` 文では直接出せない。長さや要素を取り
  出して出す。

```text
let lengths = [0.5, 0.4, 0.3];
let total = fold k in range(array_len(lengths)) from 0.0 as acc {
  acc + lengths[k]
};
let pts = collect i in range(9.0) { vec3(i * 0.2, sin(i * 0.7), 0.0) };
```

### 整数型 i32（v0.34）

個数・段数・添字のための整数型。従来は f32 で書き、個数の積の
導出などで `round()` の橋渡しが要った（f32 の積が整数をわずかに
超えて collect が1回多く回る、という実例があった）。

- リテラル：整数形式（`4`）は文脈で型が決まる。i32 が期待される
  位置（i32 ポートの引数・return、i32 との二項演算、`%` の両辺、
  配列の添字、range の回数、if の枝、i32[] の要素、i32 を取る
  組み込みの引数）では i32、それ以外では f32（従来通り）。
  `4.0` は常に f32。範囲外の整数リテラル
  （`3000000000` を i32 位置に）はコンパイルエラー。
  `-2147483648` は書ける。
- 変換は明示のみ：`i32(x)`（0方向切り捨て、NaN/inf/範囲外は
  実行時エラー）、`f32(x)`。混合演算は型エラーで、エラー文が
  変換方法を示す。
- `range(n)`：n が i32 ならループ変数も i32、f32 なら f32。
  `range(8)` は i32、`range(8.0)` は f32。collect / fold / for 共通。
- 添字 `a[i]`：i32 なら正確、f32 なら従来の丸め。
- ポート型・配列要素型（`i32[]`）・fold の状態・checkpoint
  キャッシュの対象にできる。`output` は `output i32 <v>` 行、
  i32 比較の assert 失敗は両辺の値を表示する。
- 個数を返す組み込み（`instances_count`、`array_len` 等）は
  互換のため f32 のまま。i32 が要る場合は `i32(array_len(a))`。

```text
compound chair_grid(cols: i32, rows: i32, pitch: f32)
    -> (parts: instances, chairs: i32) {
  let one = chair(0.45, 0.45, 0.45, 0.45);
  let parts = collect r in range(rows) {
    collect c in range(cols) {
      mat4_translation(vec3(f32(c) * pitch, 0.0, f32(r) * pitch))
        * one.parts
    }
  };
  return (parts, cols * rows);   // 個数の積は正確、round() 不要
}
```

### キーフレーム／カーブ補間（v0.28、Catmull-Rom v0.40）

時刻列と値列から、時刻 t の値を補間する組み込み。時刻は
`scene(t: f32)` の t でも、任意の f32 でもよい（パラメータ
アニメーション・軌跡・姿勢アニメーション用）。

- `keyframe_f32(times, values, t)`：`times: f32[]`（非減少）、
  `values: f32[]`（同じ長さ）。区間内は線形補間。
- `keyframe_vec3(times, values, t)`：`values: vec3[]`、成分ごと線形。
- `keyframe_mat4(times, values, t)`：`values: mat4[]`。各キーを
  平行移動／回転／スケールに分解し、平行移動とスケールは線形、
  回転はクォータニオン slerp（最短弧）で補間する。同じ slerp は
  `quat_slerp` として著者側にも公開されている（v1.04。回転
  ブレンドを自分で書きたい場合は下記「回転の値 quat」）。
- `keyframe_quat(times, values, t)`：`values: quat[]`（v1.16）。
  キー姿勢列を区間ごとに最短弧 slerp で補間する（区間内は
  等角速度）。姿勢だけを補間するなら TRS 分解を経由する
  `keyframe_mat4` より直接的で、平行移動・スケールは別途
  `keyframe_vec3` 等で補間して合成する。
  キー行列のせん断は
  分解で表現できないため落ちる（キー時刻ちょうどでも再合成された
  TRS 行列が返る）。負の行列式（鏡像）は x スケールの符号に
  畳み込む。
- `_smooth` 版（`keyframe_f32_smooth` 等）：区間パラメータ u を
  smoothstep（`u*u*(3-2u)`）でイージングする。キー位置で速度が
  0 になる（キーで静止してから動き出す）。無印は区間内等速で、
  キーで速度が不連続に変わる。`keyframe_quat_smooth` は
  イージングした u で slerp する形で、キー位置で角速度が
  0 になる。
- `_catmull` 版（`keyframe_f32_catmull` 等、v0.40）：
  Catmull-Rom 接線補間。各キーに接線（時刻に対する速度）
  `m_i = (v_{i+1} - v_{i-1}) / (t_{i+1} - t_{i-1})` を付け、
  区間は両端キーと接線を通る3次 Hermite 曲線になる。全キーを
  通り、キーで止まらず速度が連続する（時刻列が非一様でも
  速度連続。時刻一様なら古典的 Catmull-Rom と一致）。端キーの
  接線は片側割線で、キー2個ではちょうど線形になる。端の接線を
  調整したい場合は評価範囲外に余分なキー（ファントムキー）を
  置く。**オーバーシュートする**：隣り合うキーの値の範囲を
  超えることがある（mat4 のスケール成分も同様）。
  `keyframe_mat4_catmull` は平行移動／スケールがこの曲線、
  回転は角速度接線（キーでの log 写像の中心差分）から作る
  球面 Bézier で、角速度もキーで連続する。キー2個では通常の
  slerp に一致する。`keyframe_quat_catmull`（v1.16）はその
  回転部分だけを `quat[]` キーに直接適用する形で、同じ
  球面 Bézier 構成（接線はキーでの log 写像の中心差分、端は
  片側割線、キー2個では slerp に一致）。ループさせる場合は
  t を `mod` で包み、周期末尾に先頭キーを繰り返し置くのが
  定型だが、端の接線は片側割線なので継ぎ目で角速度が
  連続するとは限らない（他の `_catmull` 型と同じ）。継ぎ目の
  角速度まで連続させたい場合は、評価範囲外にファントムキーを
  置くか、`examples/quat_motion.scene` のように log 写像の
  接線をシーンコードで書く。
- **範囲外の t は端の値にクランプ**（保持）。ループや外挿は
  呼び出し側で明示する：`keyframe_f32(times, values, mod(t, 6.0))`
  のように t を包んでから渡す。
- 同じ時刻のキーが複数ある場合はステップになる（その時刻では
  後のキーが勝つ）。キー1個は定数。`_catmull` の接線は
  長さ0の区間（ステップ）を跨いで見ないため、ステップの前後で
  オーバーシュートが汚染しない。
- 不正なデータ（空配列、時刻列と値列の長さ不一致、時刻列が
  減少、t が NaN）は実行時エラー（stderr にメッセージ、非ゼロ
  終了）。黙って近い値で代用しない。

```text
let pose = keyframe_mat4_smooth(
  [0.0, 2.0, 3.0],
  [mat4_translation(vec3(-1.8, 0.0, 0.9)) * mat4_rotation_y(pi / 2.0),
   mat4_translation(vec3(0.0, 0.0, 0.9)) * mat4_rotation_y(pi / 2.0),
   mat4_translation(vec3(1.8, 0.0, 0.9))], t);
let seat_h = keyframe_f32_smooth([0.0, 3.0, 6.0], [0.45, 0.8, 0.45], t);
let head_q = keyframe_quat_smooth(
  [0.0, 0.6, 1.2],
  [quat_identity(),
   quat_axis_angle(vec3(1.0, 0.0, 0.0), 0.24),
   quat_identity()], t);
```

**区間タイミングの共有（v1.17）**：境界時刻列を1つの値として
持ち、全チャネルを区間番号への関数として書く定型は
`lib/timing.scene`（下記ライブラリ節）。`segment_at`（どの
区間か・進行度）、`segment_u` / `segment_u_smooth`（区間内の
正規化進行）、`segment_pulse` / `segment_pulse_smooth`
（区間に対する台形／滑らかな活動量）で、境界の変更が
1箇所の修正になる。値の補間そのものは上記キーフレーム
組み込みの担当で、同じ境界列をそのまま渡せる。

**関節階層の定型（v1.19）**：親子変換の合成は
`lib/joint.scene`（下記ライブラリ節）の2つの形で書く。
部品を関節局所座標（原点＝関節）で作るなら
`joint_child(parent, offset, rot)`（= `parent * T(offset) *
rot`）、静止姿勢を親座標で作って支点の周りに回すなら
`joint_pivot(parent, pivot, rot)`（= `parent * T(pivot) *
rot * T(-pivot)`、rot が単位なら parent そのもの）。
quat 版（`joint_child_quat` / `joint_pivot_quat`）もある。
FK チェーンは `joint_chain(root, offsets, rots)` /
`joint_chain_quat(root, offsets, quats)` が offset 列と
回転列を fold して各関節の合成フレーム列と tip を返す。
親は mat4 の値として明示的に渡す：登録簿も名前による
親参照も無く、階層は mat4 値のデータフローそのもので、
評価順序はテキストの順序。関節フレームは他の lib 接続
ポートと同じく mat4 で、剛体型が要れば `frame_of` で包む。
取り付けは `m * parts`、関節局所のアンカー点 p は
`m * p` で上位空間へ運ぶ（IK の肩位置等）。

実例は `examples/keyframes.scene`（椅子の姿勢キー、ボールの
位置キー、座面高パラメータキー）、
`experiments/exp_m_karakuri.scene`（頭のお辞儀を
`keyframe_quat_smooth` で書く。v1.16 で手書き slerp から
書き換え、49フレームの数値出力は note 文言以外バイト一致）と
`examples/catmull_path.scene`（マーカーを止まらずに巡るカート
vs `_smooth` でキーごとに止まるゴースト。キー通過・速度連続・
オーバーシュートを assert で明記）。

### instances の作り方

- `instances_one("leg", m)`：形状名（文字列リテラル、または
  shape 値。英数字・`_`・`.`・`-` のみ、空白・`/` 禁止）と
  mat4 から単一要素の集合。
  部品の寸法は mat4 のスケールで表す：
  `mat4_translation(center) * mat4_scale(vec3(w, h, d))` が定型。
- `instances_empty()`：空集合。
- `a + b` / `instances_merge(a, b)`：マージ。
- `m * a` / `instances_transform(m, a)`：全体変換。
- `instances_count(a)`：要素数（f32）。

### instances の色・材質（v0.37、発光は v0.57）

要素は明示的な材質（線形RGBの色、不透明度、粗さ、発光色
emissive）を持てる。持たない要素は従来通り形状名で色が決まる
（パレット／ハッシュ色）。色・不透明度・粗さは [0, 1] に、
発光色の各成分は [0, 100] にクランプされる（1を超える分は
強度。レンダラは陰影なしで加算してトーンマップする）。
発光は自己発光で、レンダラの間接光（--gi、v0.71）を有効に
したときだけ周囲を照らす（既定では照らさない）。
影の扱いも変わらない（不透明な発光部品は影を落とし、透明な
ものは落とさない）。材質は見た目だけの属性で、
形状名による選択・由来パス・干渉等の意味論には影響しない。
マージ・全体変換・collect・filter・without・rename・prefix を
通して保持される。

- `instances_one_material("glass", m, color, opacity, roughness
  [, emissive])`：材質付きの単一要素。`color` は vec3（線形
  RGB）、`opacity` は f32（1=不透明）、`roughness` は f32
  （0=光沢、1=マット）、`emissive` は vec3（線形RGB、省略時
  ゼロ）。
- `instances_material(a, color, opacity, roughness[, emissive])`：
  集合の全要素に材質を一括設定（材質全体の置き換え。emissive
  引数を省略すると発光はゼロになる）。コンパウンド結果の
  一部だけ変える場合は形状名で選んでから付ける定型：
  `instances_without(parts, "desk_top") +
   instances_material(instances_filter(parts, "desk_top"),
                      vec3(0.23, 0.13, 0.07), 1.0, 0.35)`。
  由来パスは保持されるが、塗った形状は集合の末尾に移る
  （without＋filter の合成順序そのまま）。形状ごとの塗り分けは
  この定型を形状の数だけ書く代わりに、形状名を引数で受ける
  `lib/paint.scene` の `paint_shape(parts, name, color, opacity,
  roughness)` / `tint_shape(parts, name, color)`（v0.51）が
  使える。由来パス単位の塗り分けは同じく `paint_path(parts,
  path, color, opacity, roughness)` / `tint_path(parts, path,
  color)`（v0.52）。色は線形RGBなので、画面で
  見慣れた sRGB の値より小さい数値になる（ウォールナット
  0.23/0.13/0.07、葉 0.07/0.35/0.10、ガラス 0.55/0.75/0.85
  が目安）。
- `instances_color(a, color)`：色だけを設定。不透明度・粗さ・
  発光は既存の材質があれば保持、無ければ既定（1 / 0.6 / ゼロ）
  になる。
- `instances_emissive(a, emissive)`（v0.57）：発光だけを設定。
  色・不透明度・粗さは既存の材質があれば保持、無ければ既定
  （黒 / 1 / 0.6）になり、純粋な発光体になる（形状名色は
  適用されなくなる）。形状／由来パス単位は `lib/paint.scene`
  の `glow_shape(parts, name, emissive)` /
  `glow_path(parts, path, emissive)`。
- `instances_material_count(a)` /
  `instances_unmaterialed_count(a)`（v0.49）：明示材質を持つ
  要素数／形状名色に落ちる要素数（f32）。和は
  `instances_count(a)`、空集合はどちらも 0。「ハッシュ色ゼロ」
  のカバレッジ主張は
  `assert "..." instances_unmaterialed_count(parts) == 0.0;`
  の1行で、失敗時は不足数が値として出る。グループ単位は
  `instances_filter_path` と合成する：
  `instances_unmaterialed_count(
     instances_filter_path(parts, "cafe/chairs"))`。
- `instances_pathed_count(a)` /
  `instances_unpathed_count(a)`（v1.03）：由来パスを持つ要素数／
  持たない要素数（f32）。材質カバレッジと同型で、和は
  `instances_count(a)`、空集合はどちらも 0。「全要素が識別
  されている」のカバレッジ主張は
  `assert "..." instances_unpathed_count(parts) == 0.0;`
  の1行（実験9は根の接頭辞1つで全体を覆う前提の代替式で
  書いていた）。geometry 側の対は
  `geometry_pathed_face_count` /
  `geometry_unpathed_face_count`（v0.75）。
- 材質の値の問い合わせ（v0.76）：集計4本。いずれも f32。
  - `instances_emissive_count(a)`：発光成分のどれかが正の
    要素数。「ランプが光っている」は
    `instances_emissive_count(parts) == 1.0`。
  - `instances_transparent_count(a)`：不透明度が 1 未満の
    要素数。材質なし要素は形状名色で不透明なので数えない。
  - `instances_max_emissive(a)`：全要素・全成分を通じた
    発光成分の最大値。何も光らなければ 0（空集合含む）。
    強さの主張は `instances_max_emissive(parts) > 1.0`。
  - `instances_min_opacity(a)`：不透明度の最小値。材質なし
    要素は 1 として扱い、空集合は 1（「透明なものは無い」
    は `instances_min_opacity(parts) == 1.0` と読める）。
  判定は厳密（発光 > 0、不透明度 < 1。設定時にクランプ
  済みなので境界は綺麗）。グループ単位はカバレッジと同じく
  `instances_filter` / `instances_filter_path` と合成する。
  個別要素の材質読み戻しは無い（集計のみ）。

出力では材質を持つ要素の instance 行の直後に
`material <r> <g> <b> <opacity> <roughness> [<er> <eg> <eb>]`
行が出る（発光三つ組はどれか非ゼロのときだけ付くので、
発光なしの出力は従来とバイト同一。下記出力形式）。
ビュー側の扱い：レンダラは色・粗さ（鏡面反射）・透明
（背面から合成、影は落とさない）・発光（陰影なし加算）を
使う。等角投影プレビューは色・透明ブレンド・発光加算。
USDエクスポートは displayColor / displayOpacity と
UsdPreviewSurface バインディング（diffuseColor / opacity /
roughness / emissiveColor。1超えもそのまま）。glTFは
emissiveFactor（1超えは KHR_materials_emissive_strength に
強度を分離）。OBJ/MTLは Ke。構造的差分は発光だけの違いも
material-changed として報告する。

```text
let glass = instances_one_material("glass",
  mat4_translation(vec3(0.0, 1.65, 0.0))
    * mat4_scale(vec3(2.06, 1.11, 0.02)),
  vec3(0.55, 0.75, 0.85), 0.32, 0.05);
let leaves = instances_color(plant_parts, vec3(0.07, 0.35, 0.10));
```

実例は `examples/materials.scene`（カフェ風：ウォールナット天板、
緑の椅子と葉、光沢のある赤いカウンター、壁の窓ガラス）と
`examples/emissive.scene`（石灯籠の火袋と紙ランプの発光）。

### プロシージャルマテリアル（位置ベース、v0.62）

材質の色を位置の関数として決める形。言語に関数値が無いため、
既存の部品集合を著者の位置関数で後から塗り替えることは
できない。代わりに**生成時に評価する**：面を多数の要素
（タイル、板の断片、壁パネル、回転体の帯）として collect で
生成し、各要素の色をその中心位置の式で決める。形状も生成で
書くのと同じ流儀。要素の大きさがそのまま模様の解像度
（テクセル）になり、細かい模様は要素数の増加として
assert できる形で現れる。

ばらつきの源は決定的な組み込み2本：

- `hash01(p, seed)`：p を含む整数格子セルと seed のハッシュ、
  [0, 1)。セル内定数。要素ごとの色むらには添字を座標に渡す。
- `noise_f32(p, seed)`：値ノイズ。セル隅の hash01 の
  smoothstep 三線形補間で連続、[0, 1]。特徴の大きさは
  p の拡大率で決める。

`lib/procedural.scene` に定型がある：`color_lerp(a, b, t)`、
`fbm_f32(p, seed)`（4オクターブの値ノイズ和）、
`checker_factor(p, cell)`（XZ 平面の市松の偶奇）、
`wood_factor(p, freq, seed)`（X 横断の年輪、ノイズで歪ませる）、
生成面3種 `checker_floor` / `plank_floor` / `panel_wall`
（署名は lib 一覧）。3種とも末尾に `palette: i32` 引数
（v1.01）を持ち、色を駆動するスカラー係数（木目・板ごとの
色むら・むら・グラデーション）を `quantize_factor(v, levels)`
でその段数に量子化する。`palette = 0` は連続（従来挙動と
ビット同一）、`palette = 1` は中段のみ。異なる材質数は
係数の組み合わせ数で抑えられる（`plank_floor` /
`panel_wall` は最大 palette²、`checker_floor` は最大
2×palette）。要素ごとに一意色だと共有出口（instanced文）で
要素ごとに別メッシュ・別材質になり共有が消えるため、
反復要素の生成面では palette を指定すること（実験10の
図書館：床216要素が一意色で材質216個、palette 8 で58個、
シーン全体269→111材質、GLB 443,088→400,480バイト）。
注意：fbm のむら係数は0.5付近に集中するため、段数が
少ないと中段に潰れてむらが消える（むらを残すなら
palette 8 前後から）。geometry 側も同じ流儀で、回転体の帯ごとに
高さの関数で色を付けてマージする（実例の花瓶）。

```text
let floor = checker_floor(8, 6, 0.5, 0.08,
  vec3(0.62, 0.58, 0.50), vec3(0.10, 0.11, 0.13),
  0.35, 7.0, 0.35, 8);
assert "coverage" instances_unmaterialed_count(floor.parts) == 0.0;
```

実例は `examples/procedural_materials.scene`（市松タイル床、
木目の板張り床、グラデーション＋むらのパネル壁、
帯グラデーションの花瓶）。同じパラメータでは毎回同じ色になる
（乱数・状態なし）。出口では要素・面ごとの単色材質として
そのまま出るため、細かい模様ほど材質数が増える。geometry 化
して UV を付ければ、面材質をテクスチャに焼いて材質1個に
畳める（v0.72、下記「geometry の UV とテクスチャベイク」）。

### instances への問い合わせ

部品集合を調べるための組み込み。形状名の引数は文字列リテラル
でも shape 値でもよい（v0.51）。由来パスの引数も文字列
リテラルでも path 値でもよい（v0.52）。

- `instances_filter(a, "tread")`：形状名が一致する要素だけの部分集合
  （順序保持）。存在しない名前なら空集合（エラーではない）。
- `instances_without(a, "tread")`：filter の補集合（順序保持）。
  存在しない名前なら何も除去されず、入力がそのまま返る
  （filter が空集合を返すのと一貫した空振り）。部分差し替えは
  「除去＋マージ」で書く：`instances_without(a, "rug") + new_rug`。
  置換専用の組み込みは無い（除去とマージで書けるため）。
- `instances_rename(a, "desk_top", "desk_top_walnut")`：形状名が
  一致する要素の名前だけを変える（トランスフォーム・順序・個数は
  不変）。材質を持たない要素では形状名がビュー側の色を決める
  ので、色の上書きにも使える（明示材質は v0.37 の
  `instances_material` / `instances_color` が正規の手段で、
  rename しても材質は保持される）。存在しない名前なら無変更。
- `instances_count_shape(a, "tread")`：形状名が一致する要素数（f32）。
  存在しない名前なら 0。
- `instances_bounds_min(a)` / `instances_bounds_max(a)`：軸並行
  バウンディングボックスの最小・最大コーナー（vec3）。各要素の
  単位箱（-0.5〜0.5）をトランスフォームした8頂点すべてを覆う。
  空集合では min が (+inf, +inf, +inf)、max が (-inf, -inf, -inf)
  （畳み込みの単位元。空集合に対する寸法 assert は値付きで失敗する）。
  全体の寸法は `instances_bounds_max(a) - instances_bounds_min(a)`。

これで、コンパウンドが返した検証用ポート（`top_y` 等）を信じず、
生成された形状そのものから検証できる：

```text
let treads = instances_filter(s.parts, "tread");
assert "top tread surface = total height (from geometry)"
  abs(instances_bounds_max(treads).y - 2.16) < 0.0001;
assert "baluster count" instances_count_shape(s.parts, "baluster") == 26.0;
```

地面高さと接地（v0.58）：地面を表すコンパウンドは上面高さを
ポート公開する慣習で、`lib/ground.scene` の `ground_patch` が
その実体（上面基準指定、`top_y` と上面中心フレームを公開）。
設置は高さを再述せず `grounded(parts, gravel.top_y)` と書く
（AABB 底面が上面に一致するよう垂直移動。原点慣習によらない）。
検証はスラブ自体を**形状名**で選んで測る：
`instances_bounds_max(instances_filter(garden, "gravel_ground")).y`。
由来パス部分木で測るとパッチ上の縁石等（上面より高い）まで
含んでしまう。部品底面は `instances_bounds_min(parts).y`。
「地面に立つ棒」は同 lib の `post(name, base, top, w, d, embed)`
（最低角が `base.y - embed` より下へ出ない。傾いた棒は角一点
接触で、底面の水平切りはしない）。実例
`examples/grounding.scene`。

### 由来パス（意味的識別子、v0.20）

要素は形状名（種類、例 `"leg"`）に加えて、著者が明示的に付ける
**由来パス**（例 `"room/chair1"`）を持てる。出力される名前は
パスと形状名を `/` でつないだもの（`room/chair1/leg`）で、
パスが無い要素は従来通り形状名だけが出る（既存シーンの出力は
不変）。

- `instances_prefix(a, "chairs/chair1")`：全要素のパスに前置する。
  部品を作るコンパウンドは自分を名乗らず、配置する側が識別子を
  付ける（配置トランスフォームと同じ側）。階層に埋め込むたびに
  前置が積み重なる：椅子に `"chairs/chair1"`、部屋全体に `"room"`
  を付けると `room/chairs/chair1/leg` になる。
- `instances_prefix(a, "chair", i)`：番号付きの形。`i`（f32 でも
  i32 でもよい。実験4で i32 が通ることを確認し明記）が
  1セグメントとして追加され `chair/2/leg` になる。collect の
  反復番号をそのまま渡すのが定型で、グループ（`"chair"`）と
  個体（`"chair/2"`）の両方が名指しできる。番号は丸めて
  [0, 999999] にクランプする（他の個数パラメータと同じ規約。
  collect の番号は通常正確な整数）。由来パスの引数は
  リテラルでも path 値（v0.52）でもよい。
- `instances_prefix_numbered(a, "chairs/chair", n)`（v0.55）：
  読みやすい個体名のためのオプトイン形。番号が末尾セグメントに
  畳み込まれ `chairs/chair2/leg` になる（実験3の摩擦：collect の
  番号付けが `chair/0` 形式になり `chair1` と両立しなかった）。
  グループは親セグメント（`"chairs"`）で、語幹だけの
  `"chairs/chair"` はセグメントではないので何にも一致しない。
  セグメント境界一致なので `"chairs/chair1"` は
  `chairs/chair12/leg` に一致しない。表示される番号は引数
  そのもので、隠れた +1 は無い：1始まりの名前は
  `instances_prefix_numbered(parts, "chairs/chair", i + 1.0)` と
  明示する。丸め・クランプ・f32/i32・path 値の扱いは番号付きの
  形と同じ。桁揃え（`chair01`）は無く、語幹が数字で終わる場合
  （`"chair2"` に 3 → `chair23`）の曖昧さも著者の責任。
  既定の番号セグメント形は不変で、グループと個体の両方を
  セグメントとして名指ししたい場合はそちらを使う。
- `instances_filter_path(a, "room/chairs")` /
  `instances_without_path(a, "room/chairs")` /
  `instances_count_path(a, "room/chairs")`：パスによる選択。
  完全名（パス＋`/`＋形状名）に対する**セグメント境界の接頭辞
  一致**で、由来の根に錨を下ろす。`"room/chairs"` は
  `room/chairs/chair1/leg` に一致するが `room/chairs2/leg` には
  一致せず、`"chair1"` は `room/chair1/leg` に一致しない。
  形状名まで含めた `"room/chairs/chair1/leg"` も書ける。
  一致なしは空集合／無除去／0（エラーではない）。
- 形状名による選択（`instances_filter` 等）は従来通り、由来の
  どこにあっても種類で一致する。`instances_rename` は種類だけを
  変え、パスは保持する。グループ内だけの材質変更は
  `without_path` ＋ `rename(filter_path(...))` ＋ マージで書く。
- パスの文法：形状名と同じ文字規則のセグメントを `/` でつないだ
  パスを指定する。リテラルのほか、let で束縛した path 値や
  path 型の引数も使える（v0.52）。セグメントは数字始まり可
  （`"chair/2"` と直接書けるため）。空セグメント・先頭/末尾の
  `/`・空白はエラー。形状名自体には `/` を含められない。
- ビュー側の扱い：色・材質と `--summary` の個数は形状名（最後の
  セグメント）で決まるため、パスを付けても見た目と要約は変わら
  ない。USDエクスポートではパスの階層がそのまま Scope の階層に
  なる（`room/chair1/leg` → `/World/room/chair1/leg/inst_<n>`。
  数字セグメントは `_2` のように変換される）。
  `--check-overlap` のグループ化は既定で instances が形状名
  単位、geometry が由来パス単位（v0.96）、
  `--overlap-by-path <深さ>`（v0.36）で両方とも由来パス
  接頭辞単位に切り替えられる。プレビューの `--hide` は形状名単位
  （`--hide` は完全名でも指定可）。

```text
// 生成後の差し替え：8脚を同一に生成し、3脚目だけ後から交換
let chairs = collect i in range(8.0) {
  instances_prefix(placed_chair(i).parts, "chair", i)
};
let swapped = instances_without_path(chairs, "chair/2")
  + instances_prefix(placed_tall_chair(2.0).parts, "chair", 2.0);
assert "third chair replaced, identity kept"
  instances_count_path(swapped, "chair/2") == 13.0;
```

読みやすい名前で同じことをする場合は番号付き命名形（v0.55）：
生成は `instances_prefix_numbered(placed_chair(i).parts,
"chairs/chair", i + 1.0)`、差し替えは
`instances_without_path(chairs, "chairs/chair3")` ＋
`instances_prefix_numbered(placed_tall_chair(2.0).parts,
"chairs/chair", 3.0)`（実例 `examples/chair_circle3.scene`）。

**連番付き部品の隙間を測る**（実行例 [slat_gap.scene](examples/slat_gap.scene)）。
`instances_prefix(board, "slat", i)` で番号を付け、移動・差し替えを
済ませた集合 `finished` から実際に出力する部品を選ぶ。0始まりの
4枚目は `"slat/3"` で、末尾の形状名を含む `slat/3/board` に一致する。
`instances_prefix_numbered` なら `slat3` になるので区別する。

```text
let key = "slat/3";
let a = instances_filter_path(finished, key);
let b = instances_filter_path(finished, "slat/4");
let valid = instances_count(a) == 1.0 && instances_count(b) == 1.0;
assert "one board per path" valid;
let gap = if valid {
  geometry_distance(instances_to_geometry(a), instances_to_geometry(b))
} else { 0.0 };
assert "clearance" valid && gap >= 0.5;
```

この例は各板が単位箱1個で、中心間隔1.5、表面間の隙間0.5。
片方でも空だと `geometry_distance` は **+inf** を返し、下限だけを
比較すると誤って合格する。assert は失敗後も評価を続けるので、
期待件数を確認し、両方が正しい場合だけ if で距離を測る。
複数部品の組なら期待件数も合わせる。プロトタイプ形状を使う場合は
両方の変換に同じ束縛表を渡す（`instances_to_geometry(a, table)`）。

上書き時の注意（実験2で確認）：

- 元コンパウンドが集合ごとのポート（`shelf_parts` 等）も返す場合、
  差し替え後もそのポートは**旧集合を指したまま**である。assert の
  参照を差し替え後の集合に更新し忘れると、旧集合を検証して静かに
  通ってしまう。安全なのは、最終的な `parts` から
  `instances_filter_path(parts, "shelf")` のように取り直して
  検証すること（検証対象が実際に出力する集合と一致する）。
- 由来パスで「消す」のは簡単だが、「同じ場所・同じ寸法で作り直す」
  ための配置フレームや元パラメータは、値（instances）からは
  復元できない。差し替えを想定するライブラリは、配置フレームや
  主要パラメータを出力ポートとして公開しておくこと。公開が無い
  場合、上書き側はライブラリのソースから数値を写すしかなく、
  ライブラリ側の変更で静かにずれる。

**配置フレームと元パラメータの公開（慣習、v0.24）**：部品を
配置するコンパウンドは、配置した部品ごとに、配置フレーム
（部品の局所座標系を親座標系へ写す mat4）と、その部品を
構築した主要パラメータを出力ポートとして公開する。差し替え側は
`frame * compound(params...).parts` の形で、配置を再計算せずに
パラメータだけ変えて作り直せる。実例は `lib/room.scene` の
`room()`（`desk_frame` / `chair1_frame` / `chair2_frame` /
`shelf_frame` と `shelf_w/d/h/rows` 等）と、それを使った
`experiments/exp_c_room_edit.scene`。

- 配置フレームは接続口フレーム（下記「接続座標系」）の一種で
  ある。接続口が「次に何かを繋ぐための口」なのに対し、配置
  フレームは「この部品がどこに置かれたか」の記録。どちらも
  mat4 ポートで、原点は部品の局所原点（家具なら床中心）、
  軸は部品の局所軸。`mat4_align` で別の場所へ移すこともできる。
- フレーム／パラメータポートは**元の配置の記録**であり、上書き
  後の現在の内容ではない。差し替え後に「今どうなっているか」を
  検証するときは、最終 `parts` から
  `instances_filter_path(parts, "shelf")` のように取り直すこと
  （上記の旧ポート注意と同じ定型）。
- 公開するパラメータは「作り直しに必要なもの」に限る。内部の
  派生値（板厚など部品コンパウンド内部の定数）は公開しない。
  集合全体の再構築に要る入力（個数・間隔・色など）は含めてよい。
- 可変個数の部品（椅子N脚など）の配置フレームは `mat4[]` で返し、
  配列インデックスと由来パスの番号セグメントを一致させる
  （`chair_frames[k]` ↔ `chairs/chair/<k>`）。並び順の定義は
  コンパウンドのコメントに明記すること（実験4）。
- 高さパラメータの基準面は既存 lib で未統一（desk の `h` は
  天板中心、chair の `seat_h` は座面中心）。新規コンパウンドは
  基準面をコメントに明記すること。天板・カウンター等の作業面は
  上面を基準にするのが読みやすい（実験4の両担当が独立に採用）。
- 人が立つ側のフレーム（`customer_frame` / `staff_frame` 等）は
  接続口フレームの応用で、原点は立つ位置の床、局所+Z は家具から
  立つ人へ向かう外向き法線（実験4で採用。立つ人の正面はその逆）。
- 壁付け部品（鏡・壁ランプ等）も原点は床面中心に置き、高さは
  `center_y` / `mount_y` のようなパラメータで与える。壁との接面の
  局所 z（背面が z=0 か、枠厚分だけ負か）はコンパウンドの
  コメントに明記すること。統合側はその値だけ壁面からずらして
  置く（実験8：両担当とも床中心原点を独立に採用したが、接面 z の
  定義は部品ごとにコメント頼みだった）。
- 吊り下げ部品（ペンダント等）は床中心原点のまま、`ceiling_y` と
  吊り下げ量（天井〜シェード下端など、基準点をコメントに明記）で
  定義する。卓上小物は床中心規約の例外として底面中心原点にし、
  `top_y` 等の公開高さにそのまま置ける形にする（実験8）。
- `footprint_min` / `footprint_max` を公開する場合は、部品の
  局所 AABB（取っ手・張り出し・傾いた付属物のはみ出しまで含む
  実形状の範囲）とする。寸法パラメータの単なるエコーではない
  （実験8で両担当が独立にこの解釈を採用）。

### 干渉チェック（v0.17）

2つの instances 集合の間で、部品ペア単位のAABB重なりを調べる。
集合全体のAABB同士ではなく、a の部品1つと b の部品1つの全ペアを
見る（家具集合のAABBは部屋全体に広がるため、集合AABB同士では
意味のある判定にならない）。

- `instances_overlap(a, b) -> bool`：全軸で正の侵入がある部品
  ペアが1つでもあれば true。**接しているだけ（侵入0）は干渉では
  ない**（床に立つ脚、本同士の接触は通る）。
- `instances_penetration(a, b) -> f32`：最も深いペア（最小軸侵入が
  最大のペア）の最小軸侵入量。符号付きで、正=干渉、0=接触、
  負=離れている（絶対値はそのペアの最も離れた軸方向の隙間。
  ユークリッド距離ではない）。
- `instances_overlap_depth(a, b) -> vec3`：最も深いペアの軸ごとの
  侵入量（正=その軸で侵入、負=その軸で離れている）。

```text
assert "desk vs chairs: no interference"
  instances_penetration(desk_parts, chair_parts) <= 0.0;
assert "furniture vs floor: contact only"
  instances_penetration(furniture, floor) <= 0.011;  // ラグ厚の許容
```

注意：

- AABB判定は回転した部品では**保守的**。AABBが重なっていても
  実物は当たっていないことがある（偽陽性）。逆に実物が当たって
  いればAABBも必ず重なる（偽陰性なし）。軸平行な家具では正確。
  正確なOBB判定は範囲外。
- どちらかが空集合ならペアが無く、penetration/depth は -inf
  （`<= 0.0` の assert は通る。形状名のタイプミスで空集合に
  なっていないかは count で別に確認すること）。
- 「どの椅子が当たっているか」は由来パスで集合を切り分けて
  表現する（`instances_filter_path`、v0.20）。全体を走査して
  候補を挙げるのはCLIの `--check-overlap`（実行・プレビュー節。
  既定のグループ化は instances が形状名単位、geometry が
  由来パス単位。`--overlap-by-path <深さ>`（v0.36）では両方とも
  由来パス接頭辞でグループ化し、同一部品内の接合（internal）と
  別部品間の衝突（cross）を区別して報告する。geometry 出力も
  走査対象で（v0.96）、パスグループ内を連結成分に割った要素
  ごとの AABB を使う。ベイク要素は頂点を共有しないため、
  同じパスを共有する反復部品（棚の柱全部、部屋中の球）が
  1つのグループ AABB に融合して偽干渉になることはない
  （言語側 `geometry_penetration` はグループ AABB のまま）。
  splats は対象外。比較する要素ペアが1つも無い場合
  （対象出力が無い、全て `--overlap-ignore` で除外、要素が
  1つだけ）は `result no-targets` と報告して終了コード2に
  なる。何も調べていないチェックが「干渉0件」として通る
  ことはない（v0.96。実験9でベイク出力のみのシーンが
  `groups 0 / cross 0` と空虚に通ったことへの対策）。
- lib 部品の接合部は内部で小さく貫入していることがある
  （chair の脚・桟の接合で約0.02、bookshelf で約0.01）。
  形状名グループ化でシーン全体の干渉0件を主張するには
  `--overlap-eps 0.03` 程度の許容が要る（実験3で確認）。
  パス粒度（`--overlap-by-path`）なら接合は internal として
  分離されるため、cross 0件は eps の細工なしに主張できる
  （カフェ実験は深さ3で internal 10 / cross 0）。
  `--overlap-eps` の既定値は 0.0001（実験6で確認）。
  グループ同士の厳密な無干渉は、由来パスで切り分けた集合同士の
  `instances_penetration(...) <= 0.0` assert で別に検証すること。
  ただし開口の内寸ちょうどにガラスを嵌めるような「接触ちょうど」
  設計では、f32 誤差で 1e-7 程度の正の侵入が出て `<= 0.0`
  assert が落ちることがある（実験7で確認。CLI の eps 既定
  0.0001 では通る）。言語 assert 側は `<= 0.0001` 程度の許容を
  付けるか、部品を 1mm 程度逃がすこと。
- 空き空間の検証（入口前・通路・開口が塞がれていないこと）は、
  出力しないプローブ箱を `instances_one` で作って家具集合との
  `instances_penetration(probe, furniture) <= 0.0` を assert する
  定型で書ける（実験3で制作担当が自作した手口）。開口寸法その
  ものは「穴」を直接測る手段が無いため、開口を作るコンパウンド
  が寸法をポートで申告し、プローブで塞がれていないことを
  裏付ける組み合わせになる。

### splats の作り方（手続き的ガウシアンスプラッティング）

写真群からの最適化ではなく、シーンプログラムからガウシアン集合を
生成・合成する。値は instances と同じく不変リストで、コンパウンドが
値として返せる。

- `splats_one(pos, scale, rot, opacity, color)`：単一ガウシアン。
  `pos` は中心（vec3）、`scale` は軸ごとの標準偏差σ（vec3、線形値。
  3DGSのlog scaleではない）、`rot` は向きを与える mat4
  （上位3x3を L として共分散 Σ = L diag(σ²) L^T。平行移動成分は
  無視される。回転・基底・せん断いずれでもよい）、`opacity` は
  0〜1（logitではない）、`color` は線形RGB 0〜1（SH係数ではない）。
  変換規約の違いは PLY エクスポータが吸収する。
- `splats_empty()`：空集合。`a + b` / `splats_merge(a, b)`：マージ。
- `m * a` / `splats_transform(m, a)`：全体変換（共分散も正確に写る）。
- `splats_count(a)`：要素数。
- `splats_bounds_min/max(a)`：位置±3σ（共分散対角の平方根×3）の
  AABB両コーナー。空集合は min=+inf / max=-inf。
- splats の向き構築に `quat` 型（v1.04）は要らない。向きは
  `mat4_rotation_*` / `mat4_basis` で作り、PLY 書き出し時の
  クォータニオンは共分散の固有分解から導出される。
- 個数をパラメータの積で導出するときは `round()` を挟むこと
  （`380.0 * 0.6` は f32 で 228 をわずかに超え、collect が
  229回回る）。

### geometry の作り方（手続き的メッシュ）

生の頂点列は書かない。高水準の生成操作を値として合成する。
回転体はプロファイル式を collect で帯に積む形でも、プロファイル
点列（vec3[]）を直接渡す形（v0.27）でも書ける。値は
instances/splats と同じく不変で、
コンパウンドが値として返せる。法線・UV 等の属性は保持
しない（法線はプレビュー／エクスポータが面から導出する）。
保持する属性は材質（v0.38）と面グループの由来パス
（v0.75、下記）。

生成操作（分割数は f32 で渡し、ランタイムが丸めて下限で
クランプする。プリミティブは中心原点、円柱・押し出しは
y ∈ [-h/2, h/2]）：

- `geometry_box(size: vec3)`：箱（8頂点・12面）
- `geometry_rounded_box(size: vec3, radius, segments)`：
  丸み付き箱（v0.69）。内側の箱（半寸法−radius）と半径
  radius の球のミンコフスキー和で、面は平ら・辺は
  四分円筒・角は球の八分体。中心原点、外寸は size。
  segments は四分円弧あたりの分割数（丸めて [1, 32] に
  クランプ）で、面の平らな部分は1区間なので面数は最大
  12*(2*segments+1)^2（segments 4 で972面、6 で2028面、
  8 で3468面。分割を増やすほど体積は解析値へ下から収束）。
  radius は [0, min(size)/2] にクランプされ、0 では
  8頂点・12面の通常の箱に退化し、最小辺の半分では
  その軸の平らな部分が消える（枕形）。頂点は位置で
  重複排除され、水密（`geometry_closed` が真）
- `geometry_sphere(radius, segments, rings)`：球
  （頂点 2+(rings-1)*segments、面 2*segments*(rings-1)）
- `geometry_cylinder(radius, height, segments)`：キャップ付き
  円柱（軸Y）
- `geometry_lathe_band(r_bottom, r_top, y_bottom, y_top, segments)`：
  Y軸回りの開いた帯（円錐台の側面）。collect で積んで回転体に
- `geometry_disc(radius, segments)`：XZ平面の扇（+Y向き）。
  回転体のキャップ用（底は回転で反転）
- `geometry_torus(path_radius, tube_radius, segments, tube_segments)`：
  トーラス（軸Y、輪はXZ平面）。壁掛け時計のリムのように輪を
  XY平面に立てたい場合は X軸回りに90度回転が要る（実験7で
  回転し忘れを目視で発見した。assert では捕まらない類）
- `geometry_helix_tube(path_radius, tube_radius, height, turns,
  segments, sides)`：螺旋に沿ったキャップ付きチューブ掃引
  （底は y=0、turns 負で左巻き）
- `geometry_extrude_polygon(sides, radius, height)`：
  正多角形プリズム（キャップ付き）
- `geometry_extrude_star(points, outer_r, inner_r, height)`：
  星型プリズム（キャップ付き）
- `geometry_extrude_profile(points: vec3[], height)`：
  任意の単純多角形（凹可）の押し出し（v0.27）。点は .x/.z が
  プロファイル平面（.y 無視）、Y方向に y ∈ [-h/2, h/2]。
  巻き方向はどちらでもよく正規化される。キャップは耳切り
  三角形分割で壁と頂点を共有し、閉じたメッシュになる。
  3点未満・面積ゼロは空メッシュ
- `geometry_lathe_profile(points: vec3[], segments)`：
  プロファイル点列の回転体（v0.27）。点は .x = 半径（>= 0）、
  .y = 高さ（.z 無視）で、下から上へ並べる。帯同士はリングを
  共有する（溶接不要）。端の半径 > 0 は軸への扇キャップ、
  半径 0 は極頂点。閉じたメッシュ。2点未満は空メッシュ。
  頂点の位相：最初の頂点は +X 軸上に来る。segments=4 では
  頂点が軸上に並ぶ菱形平面になり、面が軸に平行な四角形に
  したい場合は Y 軸回りに45度回す（実験15で実測確認。
  `geometry_extrude_polygon` も同じ位相）
- `geometry_lathe_shell(points: vec3[], segments, thickness)`：
  開いた回転殻（v0.85）。プロファイルの約束は
  `geometry_lathe_profile` と同じだが、端を軸へキャップ
  しない（ランプシェード・椀・傘の口が開いたままになる）。
  `thickness <= 0` は単一の開いた面（両端が極でなければ
  閉じていない。閉性を主張しないのが正しい形）。
  `thickness > 0` はプロファイルを平面法線方向へ内側に
  オフセットした内面（巻き反転）と両端の縁帯を足し、
  その壁厚の閉じた固体になる（符号付き体積＝材料の体積。
  角ではマイター倍率でオフセットし、内半径は0でクランプ）。
  面には由来パス `outer` / `inner` / `rim` が付くので、
  `geometry_filter_path` や lib/paint の
  `paint_geometry_path` / `glow_geometry_path` で内面だけ
  別材質・発光にできる（塗り分けの分割で頂点が複製される
  ため、閉性を主張するなら `geometry_weld` で戻す）。
  局所半径・曲率半径より厚い thickness は自己交差する
  （分割数と同じく著者の予算）。2点未満は空メッシュ
- `geometry_sweep_tube(path: vec3[], radius, sides)`：
  折れ線パスに沿ったキャップ付きチューブ掃引（v0.27）。
  フレームは平行移動（法線を接線に直交する平面へ射影）で、
  パスが強制する以上のねじれは入らない。連続する同一点は
  前の接線を再利用。2点未満は空メッシュ
- `geometry_grid(positions: vec3[], cols: i32, rows: i32)`：
  行優先（添字 = row*cols + col）の位置列を格子面に
  三角形分割する（v0.44）。セルは三角形
  `(i, i+cols, i+1)` と `(i+1, i+cols, i+cols+1)` で、
  列方向に x 増加・行方向に y 減少（吊り布）なら +Z 向き。
  頂点を著者が計算する唯一の生成操作で、fold の結果である
  布・ハイトフィールド面のためのもの。開いた面（閉じていない、
  キャップなし）。位置数が cols*rows と違う、または
  2x2 未満は実行時エラー

合成と問い合わせ：

- `geometry_empty()`：空メッシュ。`a + b` /
  `geometry_merge(a, b)`：マージ（連結のみ。**溶接はしない**：
  位置が一致してもインデックスを共有しないため、collect で
  積んだ回転体はそのままでは閉じていない）
- `geometry_weld(g, eps)`：eps グリッドで位置が一致する頂点を
  統合し退化面を落とす。回転体の継ぎ目溶接に使う
- `m * g` / `geometry_transform(m, g)`：全体変換
- `geometry_vertex_count(g)` / `geometry_face_count(g)`：個数
- `geometry_bounds_min/max(g)`：頂点のAABB両コーナー
  （空は min=+inf / max=-inf）
- `geometry_volume(g)`：符号付き体積（発散定理。外向きで正。
  閉じたメッシュでは囲まれた体積）
- `geometry_closed(g)`：水密か（全辺がちょうど2面に共有
  されるか。空メッシュは false）
- 開いたメッシュの診断（v1.10）：`geometry_closed` の真偽
  だけでは開いた発生箇所が分からない（実験11：抽出箱が
  突出部を切っても全体の真偽しか返らなかった）ための
  局所化クエリ。判定は `geometry_closed` と同じ
  インデックス辺の条件（位置が一致してもインデックスを
  共有しなければ継ぎ目として開いて数える）
  - `geometry_component_count(g)`：辺を共有して繋がる面の
    連結成分数（頂点だけの接触では繋がらない。空は0）
  - `geometry_open_component_count(g)`：共有面数が2でない
    辺を含む成分数
  - `geometry_open_edge_count(g)`：1面だけに共有される
    境界辺の数
  - `geometry_nonmanifold_edge_count(g)`：3面以上に共有
    される辺の数
  - `geometry_open_bounds_min/max(g)`：共有面数が2でない
    辺の端点のAABB（開いた辺が無ければ min=+inf /
    max=-inf、`geometry_bounds` と同じ規約）
  - `geometry_open_axis_mask(g, min, max)`：開いた辺が
    箱 [min, max] のどの面に触れているかのビットマスク
    （1=min.x、2=max.x、4=min.y、8=max.y、16=min.z、
    32=max.z。軸方向の範囲の0.1%以内を「触れている」と
    する。抽出の境界頂点は箱の面の上に乗るので、これは
    浮動小数点の丸めを吸収する余裕で、セル1個分ではない）。
    0なら開口は箱の面ではなく継ぎ目・開いた殻・溶接漏れ
  - どの名前の部品が開いているかは他クエリと同じ合成で
    読む：`geometry_open_component_count(
    geometry_filter_path(world, "cave/cliff"))`。各クエリは
    辺表を走査し直す（キャッシュは無い）

```text
// 回転体：プロファイル式を帯に積み、キャップして溶接
let wall = collect i in range(bands) {
  let t0 = i / bands;
  let t1 = (i + 1.0) / bands;
  geometry_lathe_band(profile(t0), profile(t1),
                      height * t0, height * t1, segments)
};
let vase = geometry_weld(wall + bottom_cap + top_cap, 0.0001);
assert "vase is closed" geometry_closed(vase);
```

ブーリアン演算は無い（部品同士は交差したまま重ねる）。
任意多角形プロファイルの押し出し・任意曲線の掃引は
配列型（v0.27）で書けるようになった（上記3操作）。

### geometry の色・材質（v0.38、発光は v0.57）

メッシュは面ごとの材質スロット（材質テーブルへの添字、無ければ
-1）を持てる。instances の要素単位材質（v0.37）のメッシュ版で、
意味・命名・既定値は揃えてある。材質を持たない面は従来通り
geometry 名で色が決まる。色・不透明度・粗さは [0, 1]、
発光色は [0, 100] クランプ（instances と同じ）。マージ・
collect・全体変換・weld・skin を通して保持される。

- `geometry_material(g, color, opacity, roughness[, emissive])`：
  全ての面に材質を一括設定（材質全体の置き換え。emissive
  引数を省略すると発光はゼロ）。`color` は vec3（線形RGB）、
  `opacity` は f32（1=不透明）、`roughness` は f32（0=光沢、
  1=マット）、`emissive` は vec3（線形RGB）。
- `geometry_color(g, color)`：色だけを設定。不透明度・粗さ・
  発光は面ごとに既存の材質があれば保持、無ければ既定
  （1 / 0.6 / ゼロ）。
- `geometry_emissive(g, emissive)`（v0.57）：発光だけを設定。
  色・不透明度・粗さは面ごとに保持、無ければ既定
  （黒 / 1 / 0.6）。
- `geometry_material_face_count(g)` /
  `geometry_unmaterialed_face_count(g)`（v0.49）：材質スロットを
  持つ面数／持たない（-1、geometry 名色）面数（f32）。和は
  `geometry_face_count(g)`、空メッシュはどちらも 0。全面材質の
  カバレッジ主張は
  `geometry_unmaterialed_face_count(g) == 0.0`。
- 材質の値の問い合わせ（v0.76、面単位で instances と対称）：
  `geometry_emissive_face_count(g)`（発光成分のどれかが正の
  面数）／ `geometry_transparent_face_count(g)`（不透明度
  1 未満の面数。スロット -1 の面は不透明で数えない）／
  `geometry_max_emissive(g)`（発光成分の最大値、何も
  光らなければ 0）／ `geometry_min_opacity(g)`（不透明度の
  最小値、スロット -1 は 1、空メッシュは 1）。数えるのは
  材質テーブル要素ではなく面なので、「表面のどれだけが
  光るか」がそのまま出る。グループ単位は
  `geometry_filter_path` と合成する。
- 異なる材質のメッシュ同士のマージ（`+` / collect）は両方の
  材質を保持する：テーブルは連結され（完全一致する材質は
  重複排除）、面スロットは付け替えられる。片方が勝つ・黙って
  落ちる、ということは無い。材質なしの面は -1 のまま混在できる。
- 頂点色は無い：鋭い境界での不透明度・粗さの切り替えを頂点
  分割なしに表せず、weld が統合頂点の色の仲裁を迫られるため。

出力では材質テーブルが `geometry_material` 行（テーブル要素
ごと）としてヘッダ直後に出て、face 行に材質スロットが第4要素
として付く（テーブルが空ならどちらも出ず、既存出力はバイト
同一。発光三つ組は非ゼロのときだけ付く。下記出力形式）。
ビュー側の扱い：レンダラは面ごとに色・粗さ・透明
（背面合成、影なし）・発光（陰影なし加算）を使う。
ジオメトリプレビューは面色＋透明ブレンド＋発光加算。
USDは面が一様なら Mesh への
直接バインディング、混在すれば uniform（面ごと）displayColor /
displayOpacity＋材質ごとの GeomSubset バインディング
（instances と同じ /World/Materials テーブルを共有、発光は
emissiveColor）。glTFは emissiveFactor（1超えは
KHR_materials_emissive_strength）。OBJは兄弟 .mtl
（Kd=線形RGB、Ke=発光、d=不透明度、Pr=粗さ）＋usemtl。

```text
let ceramic = geometry_material(vase_parts,
  vec3(0.10, 0.35, 0.55), 1.0, 0.08);
let spiral = rail_gold + post_matte;  // 両方の材質が残る
```

実例は `examples/geometry_materials.scene`（光沢セラミック花瓶、
マットなテラコッタ、螺旋チューブ＋柱のマージ、ガラス球＋
材質なし台座）。

### geometry の由来パス（v0.75）

geometry の面は、材質スロットと同型の**面グループ由来パス**を
持てる：パス表（文字列の列）＋面ごとのスロット（-1 = パス
なし）。同じパスを持つ面の集まりが1つの名前付き部品で、
家具3点を1つの geometry 値にマージしても
`room/armchair` / `room/table` / `room/lamp` として後から
名指しできる（実験7の摩擦：マージで部品識別が消え、材質
カバレッジと二重管理になっていた）。instances の由来パス
（v0.20）と同じ規約・同じ命名：部品を作る側は自分を名乗らず、
配置する側が前置する。内部グループ（`seat` / `back`）は
前置の下に乗る。

- `geometry_prefix(g, "room/armchair")`：全ての面のパスに
  前置する。パスなしの面は前置そのものがパスになる。
  `geometry_prefix(g, "shelf", i)`（番号セグメント形）と
  `geometry_prefix_numbered(g, "chairs/chair", n)`
  （番号付き命名形）も instances と同じ意味・同じ丸め／
  クランプ。パス引数はリテラルでも path 値でもよい。
- `geometry_filter_path(g, "room/armchair")` /
  `geometry_without_path(g, "room/armchair")` /
  `geometry_count_path(g, "room/armchair")`：セグメント境界の
  接頭辞一致による部分選択（`room/armchair` は
  `room/armchair/seat` に一致し `room/armchair2` には
  一致しない。パスなし面は何にも一致しない）。一致なしは
  空メッシュ／無除去／0。選択結果は参照される頂点だけに
  圧縮され、材質表・パス表も残った面の分だけに作り直される
  ので、選択の bounds は選択そのものを測る：
  `geometry_bounds_min(geometry_filter_path(room,
  "room/armchair"))`。
- `geometry_pathed_face_count(g)` /
  `geometry_unpathed_face_count(g)`：パスを持つ面数／持たない
  面数（v0.49 の材質カバレッジと同型。和は面数、空は 0/0）。
  全部品に名前が付いている主張は
  `geometry_unpathed_face_count(g) == 0.0`。
- パスはマージ・collect・全体変換・weld・skin・材質／UV
  割り当てを通して保持される。weld は位置で頂点を統合するが
  面のパスは各面が保持する（グループをまたぐ溶接でも識別は
  面単位で残る）。生成操作が作るメッシュはパスなしで、
  名前付けは常に明示の前置。
- 干渉問い合わせ（AABBプロキシ）：
  `geometry_penetration(a, b)` は両メッシュの**パスグループ
  ごとの AABB**（パスなし面は全体で1グループ）の全ペアの
  最小軸重なり深さの最大値。`geometry_instances_penetration
  (g, parts)` はグループ AABB と instances 各要素の箱 AABB
  の同じ量。正 = 貫入、0 = 接触、負 = 離れている（
  `instances_penetration` と同じ符号規約）。どちらかが空なら
  -inf。メッシュ全体の AABB ではなくグループ単位なのは、
  椅子がテーブルの全体 AABB の中にあるだけで貫入と誤報
  しないためで、粒度は著者の名前付けで決まる。プロキシの
  限界：回転・凹形グループの AABB は表面が触れていなくても
  重なりうる（偽陽性あり）。逆に表面が触れていれば AABB は
  必ず重なる（偽陰性なし）。注意：同じ部品を複数置くとき全個体に同一の前置を付けると
  全個体が1グループ AABB に融合し、間にある部品と偽干渉する。
  個体ごとに `geometry_prefix_numbered` で分けること（実験8）。
- 正確な距離・交差問い合わせ（v0.97）：
  `geometry_distance(a, b)` は両メッシュの**表面同士の
  最小距離**（三角形集合として。パス・材質は無視するので、
  部品単位で聞くときは `geometry_filter_path` で先に絞る）。
  常に 0 以上で、接触・交差では 0。どちらかが空なら +inf。
  `geometry_intersects(a, b)` は正確な三角形交差判定で、
  接触（面がちょうど触れる）も真。距離 0 の内訳は
  intersects が担い、「載っているが沈んでいない」は
  `geometry_intersects` かつ `geometry_penetration <= 0`、
  「隙間がこれだけある」は distance の下限 assert で書く。
  負の貫入深さ（分離に要る最小移動量）は定義が重いので
  無く、符号付きの見積もりは AABB プロキシの担当のまま。
  表面が触れずに一方が他方の内部にある包含は交差ではなく、
  distance は内壁までの隙間を返す。両メッシュに BVH を
  建てて下界優先で走査するので、面数の積にはならない
  （65k面同士の球で約0.08秒、家具ペアは数ms）。
  実例は `examples/mesh_gap.scene`（家具の隙間、寄せても
  触れないこと、天板に載った本の接触判定）。
- レイキャスト問い合わせ（v1.24）：表面の高さを著者が
  推測して置くと曲面の上で浮く（実験13の花壇の花）ため、
  表面そのものを測る問い合わせ。`geometry_raycast_distance
  / _normal / _path(g, origin, dir)` と instances 版
  `instances_raycast_distance / _normal / _path(parts,
  origin, dir)` が、レイに最初に当たる表面までの距離・
  法線・由来パスを返す（bounds_min/max と同じく問い合わせ
  ごとに再計算するので、3つは同じヒットを指す）。dir は
  内部で正規化し、距離はワールド単位。ヒット点は
  `origin + normalize(dir) * distance` で得る。両面ヒット
  （固体の内部から撃てば出口面を返す）で、法線は面の幾何
  法線（geometry は巻き方向、instances は箱の外向き。
  レイへ向けて反転しない）。同距離タイ（共有辺・共平面
  重なり）は最小の面／要素インデックスが勝ち、走査順に
  依らない。ミス（dir が零・非有限、origin 非有限を含む）
  は距離 +inf、法線零ベクトル、パスは空パス `""`（リテラル
  では書けない値）。geometry のヒットは面の由来パス
  （パスなし面は `""`）、instances のヒットは要素の完全名
  （パス + `/` + 形状名、パスなしは形状名のみ）。instances
  は単位箱として当たる（プロトタイプ束縛形状は箱で当たり、
  実形状で測るなら `instances_to_geometry` のベイクへ
  撃つ）。材質は無視する（透明板もレイを止める。透かして
  測るなら先に部分選択する）。表面ちょうどから撃てば距離
  0 なので、配置レイは表面より上から余裕を持って撃つ。
  費用：geometry は問い合わせごとに距離 BVH を建てる
  （O(n log n) 構築＋出力感応な走査）、instances は要素数
  に線形（1要素12三角形）。多数のレイを1部品へ撃つなら
  `geometry_filter_path` / `instances_filter_path` で先に
  絞る。倍精度演算なので native と Wasm でビット一致する。
  混在支持（instances＋geometry の近い方）と配置定型は
  `lib/raycast.scene`（下記ライブラリ節）。実例は
  `examples/raycast_placement.scene` と実験13の花壇。
- 出力：パス表は `geometry_path <path>` 行として材質表の
  後に出て、face 行にパススロットが第5要素として付く
  （材質表が無くても材質スロット -1 が第4要素に付く）。
  パス表が空ならどちらも出ず、既存出力はバイト同一。
- 出口の写像：USD はパスごとに GeomSubset
  （`familyName = "llvm_dcc_path"`、正確なパスは
  `custom string llvm_dcc:path` 属性。材質 GeomSubset と
  併存）。glTF はプリミティブを（材質、パスグループ）で
  分割し `extras: {"llvm_dcc_path": "<path>"}` を付ける。
  OBJ はパスグループを `g <path>` グループにする。
  レンダラ／プレビューはパスを無視する（見た目は材質で
  決まる）。

実例は `examples/geometry_paths.scene`（造形家具3点を
マージし、部分選択・bounds・干渉・カバレッジを assert）。

### 面数予算（v0.78）

造形部品主体のシーンは面数が想定より膨らみやすく
（実験7の書斎は83.5k面、レンダ14秒／GI 42秒）、反復確認の
コストは面数に直結する。見積もりと調整の定型：

- **可視化**：`--summary` が面数の内訳を出す。出力
  geometry ごとの `summary geometry <name> <verts> <faces>`、
  由来パスごとの `summary geometry_path <path> <faces>`
  （パス付き面がある場合のみ、パスなし分は `(none)` 行で
  合計が `geometry_faces` に一致）、instances の箱12面×個数
  の `summary instance_faces` と合計 `summary total_faces`
  （splats は面ではないので含まない）。重い部品はレンダ
  前にこの内訳で名指しできる。部品に由来パスを付けておく
  ことが前提（マージしても内訳が残る）。
- **予算 assert**：上限をシーンに固定する。
  `assert "face budget" geometry_face_count(room) <= 60000.0;`
  の1行で、部品追加や分割数変更で膨らんだら失敗として
  出る（下限のみの assert は予算にならない）。グループ単位
  は `geometry_count_path(room, "room/shelf")` との合成。
- **分割数の調整**：lib/furniture の全家具は `detail`
  （0.25〜2）を取り、テッセレーション分割数を
  `detail_segments(base, detail)`（lib/parts、
  `max(min(base, 2), round(base * detail))`、detail 1.0 で
  恒等）で一括スケールする。シーンパラメータとして
  `scene(detail: f32 = 1.0 in [0.25, 2.0])` と宣言すれば、
  `--param detail=0.5` やレンダラの `--param detail=0.5`
  で反復用に落とせる。構造的な個数（本スロット・ボタン・
  プロファイル点数）はスケールしないので、面数の下限は
  構造が決める（実例では本の11,400面）。回転体は detail に
  線形、クッション（丸み箱）はほぼ二乗で効く。

実例は `examples/face_budget.scene`（家具8点のコーナー、
detail 1.0 で45,852面・0.5で29,586面・0.25で24,698面、
予算 assert 付き）。

### geometry の UV とテクスチャベイク（v0.72、球・箱投影はv0.87、継ぎ目分割はv0.89、USD出口はv0.91）

geometry 値は頂点ごとの UV 属性を持てる（全頂点にあるか
全く無いかの二択）。規約は glTF と同じ：(0,0) がテクスチャ
画像の左上、v は画像の下向きに増える。生成操作は UV を
自動では付けない（材質と同じく明示割り当て。付けない
シーンの数値出力は従来とバイト同一）。割り当ては位置の
関数として決定的に計算する：

- `geometry_has_uv(g)` -> bool：UV を持つか。
- `geometry_uv_planar(g, scale)`：uv = (x, z) * scale。
  床・屋根・地形の真上投影。scale で [0,1] へ収めるのは
  著者の仕事（範囲外は出口側で繰り返し／クランプ）。
- `geometry_uv_cylindrical(g, v_scale)`：Y 軸まわりの
  円筒投影。u = atan2(z, x) / (2*pi)（[0,1) に正規化。
  u = 0 は +X、+Z へ向けて増える）、v = -y * v_scale
  （上ほど v 小）。回転体・円柱・花瓶用。u の継ぎ目は
  +X 子午線にあり、割り当て時に継ぎ目頂点が分割される
  （v0.89。下記）。
- `geometry_uv_spherical(g)`（v0.87）：原点まわりの
  経緯度投影。u は円筒と同じ、v = acos(y/r) / pi
  （+Y 極で0、-Y 極で1）。最初から [0,1]^2 に収まるので
  scale 引数は無い。地球儀・丸い小物用。原点を中心とする
  局所空間で付けてから配置する（変換は UV を保持）。
  u の継ぎ目は円筒と同じ +X 子午線で、継ぎ目頂点の分割も
  同じ。極では u が退化し（極頂点は u=0、継ぎ目に接する
  極の三角形では複製側が u=1 になる）、極の三角形は
  テクスチャを横に潰す（経緯度投影の常）。原点にある
  頂点は方向が無いので (0, 0.5) になる。
- `geometry_uv_box(g, scale)`（v0.87）：面ごとの支配軸
  投影（DCC の箱マッピング）。各面は法線の最大成分の軸
  に沿って投影し、残り2座標×scale が uv になる。向きは
  どの面でも外から見て鏡像にならないよう揃える
  （+Y 面は平面投影と一致）。全ての面が同じテクスチャ
  空間を共有するので、繰り返しテクスチャを貼る形であり、
  面材質のベイクは全ての面で uv 空間の模様が一致する
  場合にだけ正しい（実例の木箱は6面同一パネルで一致
  させる）。投影の違う面に共有される頂点は投影ごとに
  分割される（鋭い箱は8→24頂点）ため、割り当て後は
  `geometry_closed` が偽になる。閉性は割り当て前に確認
  すること（後で weld すると継ぎ目の UV が崩れる）。
  支配軸の同点は x、y、z の順で決まり、退化面
  （面積0）は +Y として投影する。三平面投影は無い：
  法線の重みで3枚のテクスチャをシェーディング時に
  混ぜる方式で、頂点 UV 属性では表現できないため、
  材質シェーダ側の話として残す。箱投影がベイク・
  エクスポート可能な近似になる。
- `geometry_uv_transform(g, su, sv, ou, ov)`：
  uv = uv * (su, sv) + (ou, ov)。UV が無い geometry では
  実行時エラー（黙って作らない）。su が整数でないと
  継ぎ目の跳びが 1 の整数倍でなくなり、繰り返し
  サンプリングと合わなくなる点に注意。

継ぎ目頂点の分割（v0.89、円筒・球）：角の u の幅が 0.5 を
超える面は継ぎ目をまたぐと読み（1面が半周より細かい
分割を前提とする。粗い面は短い側の回りとして読む）、
低 u 側の角を u+1 の複製頂点に繋ぎ替える。継ぎ目の面は
u が 0.98..1.02 のように連続して読め、繰り返し（REPEAT）
サンプラの下で素の補間・ラスタライズが正しくなる。
元の頂点は順序も値もそのままで、複製は面・角の初出順に
末尾へ追加される。継ぎ目をまたぐ面が無いメッシュは
従来とバイト同一。代償は箱投影と同じで、複製により
割り当て後は `geometry_closed` が偽になる（分割が起きた
場合）。閉性は割り当て前に確認し、weld も割り当て前に
済ませること（後で weld すると複製が潰れて継ぎ目が
戻る）。角が実際に半周以上に広がる面（極をまたぐ箱等）
はどの分岐でも u の幅が残る。これは継ぎ目ではなく
経緯度投影の極の潰れ。

保持の意味論：マージ・collect では片方だけ UV を持つ場合、
無い側は (0,0) で埋めて属性を残す。全体変換・skin・材質
設定は UV を保持する。weld は位置のみで統合し、残る頂点
（量子化グループ内の最小添字）の UV が勝つため、UV の
継ぎ目を weld すると継ぎ目の UV が崩れる。順序は
「weld してから UV を付ける」が定型。

出力では UV がある場合のみ vertex 行に u v が付く
（`vertex <x> <y> <z> <u> <v>`。下記出力形式）。
出口の写像：glTF は TEXCOORD_0（そのまま）、USD は
primvars:st（vertex 補間、v 反転。st の原点は左下）、
OBJ は vt 行＋面 `f a/a/a`（v 反転）。UV が無ければ
従来通り何も出ない。

テクスチャベイクはツール `tools/bake_texture.py`：面材質
（生成時に評価済みの位置→色）を UV 経由でラスタライズし、
PNG テクスチャ＋材質1個の GLB を出す。`-o out.usda` では
同じベイクが USDA テキスト＋隣に置く PNG 群になる
（v0.91。USDA は画像を埋め込めないため、テクスチャの
asset パスは USDA ファイルからの相対パスで、USDA と PNG 群が
1つのアセットとして一緒に移動する。PNG 自体は GLB 出口と
共通で、粗さ PNG は metallicRoughness 画像のまま、USD 側は
G チャネルだけを読む）。USD 側の材質は
`/World/Materials/baked` の UsdPreviewSurface で、
diffuse / roughness / emissive の UsdUVTexture を
UsdPrimvarReader_float2（`primvars:st`、vertex 補間、
v 反転）経由で接続する。wrapS/wrapT は両軸 `repeat`
（glTF サンプラと同じで、継ぎ目分割済み UV の u>1 が
そのまま正しくサンプリングされる）、sourceColorSpace は
diffuse/emissive が `sRGB`、粗さが `raw`（線形値）。
ばらつく発光の正規化はテクスチャノードの `scale` で
戻す（強度1以下も含む。GLB 側は emissiveFactor の灰色で
同じことをする）。一様な粗さ・発光は GLB と同じく
材質パラメータ（surface 入力）のまま。不透明度は、
透明な材質がある場合だけ diffuse のアルファに接続する
（GLB の alphaMode 判定と同じ。未塗布テクセルは透明黒
なので、不透明ベイクに穴を開けないため）。メッシュは
滑らかな頂点法線と `doubleSided` を持ち（GLB と同じ
陰影にするため。export_usd は法線をレンダラ任せに
する）、displayColor は出さない（バインディングが
見た目の正で、定数色のフォールバックはベイクを
偽るため）。色は線形→sRGB、
不透明度はアルファ。粗さ・発光は、面材質の間でばらつく
場合だけテクスチャに焼く（v0.86）：粗さは
metallicRoughnessTexture の G チャネル（線形。R=255 は
遮蔽中立、B=0 は非金属。roughnessFactor は 1.0）、発光は
emissiveTexture（sRGB。最強成分で正規化し、emissiveFactor
は白、1 を超える分は KHR_materials_emissive_strength）。
一様な粗さ・発光は従来通り材質パラメータのままで、
テクスチャは増えない（未参照の材質表要素は判定に数え
ない）。追加チャネルの PNG は基本 PNG の隣に
`<stem>_roughness.png` / `<stem>_emissive.png` で出る。
材質なしの面は焼かずに数えて報告する。重なった
UV では後の面が勝つ（描画順＝面の出現順、決定的）。
円筒・球の継ぎ目は割り当て時の分割（v0.89）で面内の u が
連続しており、ラスタライズはピクセルをテクスチャサイズで
剰余を取るため、フラグ無しで正しく焼ける。`--wrap` は
分割されていない旧UV（u が 1→0 に跳ぶ三角形）向けに残す
（既定オフ：テクスチャの大半を張る平面三角形と継ぎ目の
細片は UV 値だけでは区別できないため、著者が明示する。
v 軸の折り返しは未対応）。

```text
let floor = geometry_uv_transform(
  geometry_uv_planar(plank_mesh, 1.0),
  1.0 / 4.8, 1.0 / 3.6, 0.5, 0.5);   // [0,1]^2 へ
assert "floor has uv" geometry_has_uv(floor);
```

```sh
python3 tools/bake_texture.py examples/texture_bake.scene --geometry floor --size 512
python3 tools/bake_texture.py examples/texture_bake.scene --geometry vase --size 256
# USD出口（v0.91）: USDA＋PNG群（assetパスは相対）
python3 tools/bake_texture.py examples/uv_projections.scene --geometry globe --size 512 -o build/globe_baked.usda
python3 tools/bake_texture.py examples/texture_bake.scene --geometry panel --size 256 -o build/panel_baked.usda
```

ベイク結果の確認はレンダラでGLBを直接描く（v0.88）：
`tools/render.py <file>.glb`（.gltf も可）はノード階層と
PBR材質を読み、baseColor / metallicRoughness（Gチャネル）/
emissive テクスチャを TEXCOORD_0 経由でバイリニア
サンプリングする（NEARESTとサンプラのwrapモード
REPEAT/CLAMP/MIRROREDを尊重。base/emissiveはsRGB→線形化、
粗さは線形のまま。ファクタはテクセルに乗算、alphaMode
BLENDは透明合成、MASKはalphaCutoffで二値化、発光強度拡張
対応）。面材質版のシーンレンダと見比べれば、UVの向き・
色変換・埋め込みまで含めた出口の一致を確認できる。
円筒・球の継ぎ目は割り当て時の分割（v0.89）で出口UV自体が
連続しているため、フラグ無しで筋は出ない（実エンジンでも
同じ）。分割されていない旧UVでは素の補間でテクスチャ全体を
掃く筋が出る（共有継ぎ目頂点の常）。その場合はレンダの
`--texture-wrap-u` で補間を継ぎ目越えにできる（このレンダ
だけの手当てで、出口のUV自体は変わらない）。
metallic・normal/occlusionテクスチャは無視（後者は注記）、
アニメーション/スキン/モーフは静止・バインド姿勢＋注記、
ミップマップは無し。シーンモード（.scene入力）の陰影は
従来通りで、数値出力のUVは使わない。

実例は `examples/texture_bake.scene`（木目板張り床768要素の
geometry 化＋平面UV、花瓶の帯グラデーション＋円筒UV、
粗さ市松＋発光ストライプのパネル）と
`examples/uv_projections.scene`（球投影の地球儀＝
大陸タイル＋球芯、箱投影の木箱＝6面同一の板パネル）。
実測：床は材質768個→1個（512x512 PNG 8,742バイト、
GLB 317,356バイト。焼かない素の glTF はシーン全体で
材質798個・698,416バイト）、花瓶は30個→1個。パネルは
材質3個→1個＋粗さ・発光テクスチャ（256x256、GLB
44,868バイト）。床・花瓶は一様な粗さ・発光なしのため
v0.72 と同じ1テクスチャのまま。地球儀は材質299個→1個
（512x512、継ぎ目分割済みでフラグ無し。塗布率99.6%、
PNGは旧 `--wrap` ベイクとバイト同一）、
木箱は6個→1個（256x256、塗布率98.4%）。ベイクGLBの
レンダと面材質版の同一カメラ比較では平均絶対差が
地球儀1.07/255・木箱1.90/255（v0.88実測。差は主に
境界のバイリニア平滑と8bit量子化）。USD出口（v0.91）では
地球儀が USDA 869,037バイト＋PNG 2枚（diffuse＋粗さ。
頂点・面・st・法線をテキストで持つため GLB より大きい）、
パネルが USDA 105,601バイト＋PNG 3枚で、どちらも実 pxr で
開いて接続・wrap・色空間・発光 scale を読み戻して検証済み
（tests/test_usd_pxr.py）。実 Maya/UE 取り込みは未検証。

### instances の geometry 化（v0.59）

`instances_to_geometry(parts) -> geometry` は部品集合を
メッシュにベイクする。各要素の単位箱（-0.5〜0.5、
`instances_bounds` やビューが使うのと同じ箱）が要素の
トランスフォームの下で8頂点・12面になり、要素順に並ぶ。
鏡像トランスフォーム（行列式が負）では面の巻き方向が反転し
外向きが保たれる（`geometry_transform` と同じ規則）ので、
符号付き体積は要素ごとの |行列式| の和になる。明示材質は
面ごとの材質スロットになる（完全一致する材質は重複排除、
発光含む）。材質なしの要素はスロット -1。

**識別子は面グループ由来パスとして残る**（v0.75）：各要素の
完全名（由来パス＋形状名、例 `room/chair1/leg`。パスなし
要素は形状名だけ）がその要素の12面のパスになるので、
ベイク後も `geometry_filter_path` で部品を名指しできる。
ただし材質なし部品は形状名色を失い geometry 名色に落ちる
（名前は色キーではなく識別子として残る）。色が重要なら
ベイク前にカバレッジを assert する
（`instances_unmaterialed_count(parts) == 0.0`）。
空集合は空メッシュ。逆方向（geometry → instances）は無い。

用途は箱部品とメッシュ部品（球・回転体・掃引等、箱では
書けない形）の混在シーンを一系統で検証・出力すること：

```text
assert "coverage before bake"
  instances_unmaterialed_count(box_parts) == 0.0;
let whole = instances_to_geometry(box_parts) + mesh_parts;
assert "fully materialed" geometry_unmaterialed_face_count(whole) == 0.0;
assert "watertight" geometry_closed(whole);
geometry "garden" whole;
```

ベイク後の問い合わせは geometry 側（bounds / volume /
closed / 材質カバレッジ / 由来パスの部分選択）で統一され、
出力も1つの geometry になる。干渉はベイク前の
`instances_penetration`（箱同士）に加え、ベイク後の
`geometry_penetration` / `geometry_instances_penetration`
（パスグループ AABB プロキシ、v0.75）に加え、正確な
`geometry_distance` / `geometry_intersects`（v0.97）でも
確認できる。
著者側の値は分けたままでよい：統一されるのは検証と出力の
形だけである。実例は
`examples/garden_mesh.scene`（石灯籠の笠＝回転体・宝珠＝球・
松の幹＝掃引・葉＝潰した球と、箱部品の砂利・垣根・灯籠本体）。

### プロトタイプ束縛（v0.94）

`prototypes` 型は形状名→geometry の束縛表で、
`instances_to_geometry(parts, table)` の2引数形で適用する。
束縛された形状名の要素は単位箱ではなくプロトタイプ
geometry を要素トランスフォームの下でベイクし、束縛の無い
形状は従来通り箱になる。

```text
let table = prototypes_empty();
let table = prototypes_bind(table, "leg", leg_proto);
let table = prototypes_bind(table, "seat", seat_proto);
let mesh = instances_to_geometry(parts, table);
```

表の構築は逐次再束縛（v1.03）で1束縛1行に書くのが定型
（入れ子にしない。束縛の追加・削除が1行の差分になる）。

- **束縛は値**。全体登録（形状名の意味がシーン全体で
  決まる形）は無い。同じ `"leg"` が場面ごとに違う実体に
  なってよく、バリエーションは別の表を同じ部品集合に
  適用すること。表はコンパウンドのポートで受け渡しできる。
- **プロトタイプは単位箱空間で造形する**（-0.5〜0.5）。
  要素トランスフォームは配置と寸法を兼ねるので、箱のときと
  同じ変換がそのまま実体を形作る（脚要素のスケール
  (0.04, 0.45, 0.04) が単位高さの旋盤脚をその脚にする）。
  立方体へのクランプはしない：はみ出しは著者の造形判断で、
  instances 側の bounds / 干渉は束縛の有無によらず箱
  プロキシのまま（正確な bounds はベイク後の geometry 側）。
  `lib/parts.scene` の部品は y=0 に立つので、中心へ
  -0.5 ずらしてから束縛するのが定型。
- **再束縛は置き換え**（鎖は順に読み、後が勝つ）。
  入力の表は変わらない（値意味論）。要素に無い形状名への
  束縛はベイク時に何もしない（`instances_filter` の
  不在と同じ）。空の geometry を束縛するとその要素は
  消える（抑制の明示形）。
- **材質**：要素の明示材質はプロトタイプの全面を上書き
  する（形状名で塗る定型がそのまま効く）。材質なし要素は
  プロトタイプ自身の面材質を保持する。
- **部分塗り（v1.02）**：
  `prototypes_bind_paint(table, "book", proto, "cover")` は
  要素材質をプロトタイプ内部パスの `"cover"` 以下
  （セグメント境界接頭辞）の面にだけ適用し、残りは
  プロトタイプ自身の面材質を保持する。本の表紙色だけ
  要素ごとに変え、ページと帯は固定、という形。複数領域を
  同じ色で塗る場合は `"paint/cover"`・`"paint/band"` の
  ように共通接頭辞の下に置いて `"paint"` を指定する。
  塗れる色は要素材質の1色だけ。塗り範囲に一致する面が
  無ければ要素材質は使われず、内部パスを持たない面は
  決して塗られない。要素に材質が無ければ全面
  プロトタイプ材質。再束縛は塗り範囲も含めて置き換える。
  塗り範囲は束縛ごとに固定されるため、共有表現の
  バリアント数（プロトタイプ×要素材質）は全面上書きと
  同じ。実例は `examples/book_paint.scene`（本72冊・
  表紙6色＋既定色、ページ／真鍮帯は固定）。
- **由来パス**：要素の完全名が面グループパスになり、
  プロトタイプ内部のパスはその下に入る
  （`room/chair1/leg/outer`）。UV は保持され、使われた
  プロトタイプのどれかに UV があれば結果にも付き、
  箱要素は (0, 0) で埋まる（マージと同じ規則）。
  鏡像変換では巻き方向が反転する。
- 要素順と要素内の面順は保持され、頂点は要素ごとに複製
  される（共有しない）。面数は単純な和で予算が読める。
- `prototypes_count(table)` / `prototypes_has(table, "leg")`
  で束縛を assert できる。
- **干渉確認（実験9で確認、v0.96で解消）**：ベイク済み
  geometry だけを出力するシーンでは、CLI の
  `--check-overlap` が対象の instances が無く
  `groups 0 / cross 0` と空虚に通っていた。v0.96 から
  geometry 出力も走査対象になり（パスグループ内の連結成分
  ごとの AABB。ベイク要素は頂点非共有なので要素粒度が
  戻る）、子供部屋（実験9）は診断用コピー無しで
  `--overlap-by-path 2 --overlap-ignore floor,wall,glass,rug`
  が internal 7 / cross 0 を出す。比較対象が無いチェックは
  `result no-targets`＋終了コード2で、空虚な通過はしない。
  ベイク前の箱プロキシ assert（`instances_penetration`）との
  併用は従来通り有効（箱と実形状で粒度が違う）。
- **箱プロキシとのずれ（実験9で確認）**：単位箱を満たさ
  ないプロトタイプ（トーラスの管、球の角など）は、
  instances 側の箱が実形状より大きく、干渉 assert が
  偽陽性になることがある。要素の size を実形状に寄せる
  か、許容を付ける。また回転した要素の size は
  プロトタイプ空間での寸法で、世界の軸方向の厚みは
  回転後の対応軸で決まる。

- **共有表現で出す（v0.98）**：ベイクは要素ごとに頂点を
  複製するので、同じ椅子24脚では面数もファイルも要素数倍に
  膨らむ。`instanced parts with table;` 文は部品集合と束縛表を
  共有表現のまま出力する（ベイクの対になる出口）。
  意味論はベイクと同一：使われた束縛だけが表の順に出て、
  要素に無い形状名への束縛は出ず、空の束縛は要素を抑制し、
  未束縛は箱、要素の明示材質が全面を上書きし（部分塗り
  束縛では塗り範囲の面だけ、v1.02）、材質なしは
  プロトタイプ面材質を保持し、内部パスは要素名の下に入る。
  要素の完全名（由来パス）と一般 mat4 はそのまま渡る。
  数値出力では `instanced` ブロック（下記出力形式）になり、
  要素行は通常の `instance` 行なので、ブロックを知らない
  道具でも要素は箱粒度で見える（プロトタイプ行は別キーワード
  で、geometry ブロックと誤認されない）。
  出口の写像：glTF は（プロトタイプ×材質上書き）ごとの共有
  メッシュ＋要素ごとのノード（静的は行列そのまま、フレーム列は
  TRS チャネル）、USD は `/World/Prototypes` 配下の共有プリム＋
  要素ごとの instanceable 参照プリム（`xformOp:transform` に
  行列、フレーム列は timeSamples）。未束縛要素は従来の箱。
  フレーム間でプロトタイプ・要素名・材質が変わるシーンは
  エラー（動くのは要素トランスフォームだけ。材質・トポロジの
  既存契約と同じ）。レンダラとプレイグラウンド（v1.13）と
  プレビュー（preview_iso／preview_gif／preview_geometry、
  v1.14）はプロトタイプ実体を展開して描く（部分塗りの
  材質解決・鏡像の巻き反転・空束縛の抑制までベイク
  意味論通り。未束縛要素は箱）。構造差分（v1.14）は
  プロトタイプ定義（形・材質表・パス表・部分塗りの範囲）と
  要素の束縛有無も比較するので、要素行が不変でも
  プロトタイプだけの変更は差分になる。OBJ／テクスチャ
  ベイクは geometry 対象なので先にベイクすること。
  実例は `examples/instanced_chairs.scene`（椅子24脚・313要素・
  束縛5。ベイク90,444面に対し GLB 93KB／USDA 211KB。
  ベイク版は GLB 2.2MB／USDA 9.0MB）。
  共有の効きは材質の一意性に強く依存する：メッシュは
  （プロトタイプ×材質上書き）ごとに分かれるので、要素色を
  連続ハッシュで付けると要素ごとに別メッシュ・別材質になり
  共有がほぼ消える。反復要素の色はパレット×明度数段階の
  ように**量子化**すること（実験10：本色を連続値から
  9色×3段階に量子化して材質1,303個→269個、GLB
  1.77MB→443KB）。`plank_floor` 等のプロシージャル生成面は
  `palette` 引数（v1.01、0 = 連続）で係数を量子化でき、
  材質数を係数の組み合わせ数以下に抑えられる（図書館の
  床は palette 8 で216→58材質）。

実例は `examples/prototype_dining.scene`（箱の椅子4脚と机を
旋盤脚・クッション座面・モールディング笠木・丸み天板で
ベイク。引き出しと床は未束縛で箱のまま。59要素が
箱ベイク708面→17,348面、assert 14件）。

### スキニング（頂点ウェイトによるメッシュ変形、v0.31）

線形ブレンドスキニングを値の操作として書く。意味は明示的で、
暗黙の手順は無い：

- `geometry_skin(g, weights, bones)`：バインドポーズのメッシュ
  `g` を変形する。頂点 i は
  `Σ_j weights[i * ボーン数 + j] * (bones[j] * p_i)` へ移る。
- `weights` は長さ `頂点数 * ボーン数` のフラットな `f32[]`
  （頂点ごとの行優先）。全頂点×全ボーンの密な形式で、影響
  ボーン数の上限や疎なインデックス列は無い（0 が無影響）。
- **ウェイトはそのまま使う：正規化もクランプもしない。**
  行の和が 0.5 なら頂点は原点側へ半分引かれる。それは著者の
  述べた意図として扱い、黙って直さない。
- `bones` は `mat4[]` で、**バインドポーズからの相対変換**。
  全ボーンが単位行列なら `g` がそのまま返る。バインド逆行列は
  処理系が計算しない。関節点 J の周りの回転は
  `mat4_translation(J) * 回転 * mat4_translation(-J)` と明示的に
  合成する。絶対配置しか無い場合は著者が相対変換へ直す。
- 面はインデックス・巻き方向ともそのままコピーされる。法線は
  変形後の面から導出され、体積・閉性クエリは変形後も使える
  （鏡像ボーンでは符号付き体積が反転する、そのまま）。
- 不正な形（ボーン0個、weights 長不一致、NaN ウェイト）は
  実行時エラー。黙ってフォールバックしない。

IKチェーンの関節位置からボーン行列を作る橋渡しは
`lib/skinning.scene` の `skin_chain_bones(bind, current, up)`
（v0.32、ライブラリ節参照）。ねじれは平行移動フレームで
決まり、制御はできない。

ウェイト配列の生成支援：

- `geometry_skin_weights(g, anchors, radius) -> f32[]`：ボーン
  ごとにアンカー点（`vec3[]`）を与え、距離で減衰するウェイトを
  生成する。生の影響は `q = 1 - (d/radius)^2` として `q^2`
  （`d < radius`、それ以外 0。アンカー位置と縁で傾き0）。
  **各頂点の行は和が1になるよう正規化される**（正規化はこの
  ヘルパーの明記された契約で、`geometry_skin` 自体はしない）。
  どのアンカーの半径にも入らない頂点は最近傍アンカーに
  ウェイト1で束縛される（同距離は小さい添字）。`radius` は
  正で有限、アンカーは1個以上必須（違反は実行時エラー）。

```text
// 2ボーンの腕：上腕は固定、前腕は肘の周りに回転
let weights = geometry_skin_weights(
  arm, [vec3(0.0, 0.8, 0.0), vec3(0.0, 2.4, 0.0)], 1.7);
let fore = mat4_translation(elbow) * mat4_rotation_z(-angle)
  * mat4_translation(vec3(0.0, -1.6, 0.0));
let bent = geometry_skin(arm, weights, [mat4_identity(), fore]);
assert "still closed" geometry_closed(bent);
```

手書きウェイトも書ける（collect で頂点×ボーン分を生成する）。
頂点数が多い場合はヘルパーか collect 生成が現実的で、
リテラル列挙は想定していない。デュアルクォータニオン等の
体積保存ブレンドは無い（線形ブレンドの体積減少は assert で
上限を押さえるのが作法。examples/skinning.scene 参照）。

### field の作り方（符号付き距離場／メタボール）

形状を「点→表面までの距離」の場として書く。内部で負、外部で
正。位相（継ぎ目・溶接・閉性）の管理は無く、滑らかに融合した
塊・格子・CSGで削った形が式で書ける。値は不変で、コンパウンド
が値として返せる。場そのものを出力する文は無く、
`field_to_geometry` でメッシュに抽出してから `geometry` 文で出す。

プリミティブ（中心原点。box は全体寸法、cylinder/torus は軸Y）：

- `field_sphere(radius)`
- `field_box(size: vec3)`
- `field_torus(path_radius, tube_radius)`
- `field_capsule(a: vec3, b: vec3, radius)`：線分a-bの周りの
  カプセル（a == b なら球）
- `field_cylinder(radius, height)`：キャップ付き、y ∈ [-h/2, h/2]
- `field_plane(normal: vec3, offset)`：半空間。
  dot(normal, p) < offset が内部（法線は正規化される）
- `field_mandelbulb(power, iterations)`：マンデルバルブ
  （v1.07）。球面座標での反復 z ← z^power + c の脱出時間に
  基づく距離推定 `0.5 * log(r) * r / dr` を返す、唯一の
  脱出時間プリミティブ。**厳密な SDF ではない**：符号が
  内外の判定（境界付近では推定器の誤差の範囲で）、大きさは
  近似で、勾配の長さは一般に1ではない。power は [2, 16] に
  クランプ、iterations は丸めて [1, 64] にクランプ
  （非有限は power 8 / iterations 12 にフォールバック）。
  単位スケールで固体は [-2, 2]^3 の中（実際は概ね
  [-1.05, 1.05]^3）、長軸は +Y 方向。配置とスケールは
  transform で行う。中心点は慣習として値 -1・勾配零。
  抽出費用に注意：表面がフラクタルなため、cells に対する
  面数の増え方が滑らかな形状より速い（power 8、
  [-1.35, 1.35]^3 の抽出で cells 48→46,620面、
  64→92,720面、80→159,924面、96→246,792面、
  128→503,088面。examples/mandelbulb.scene 参照）。
  著者定義の距離関数は無い（関数値が無い言語では
  コンパウンドを抽出器に渡せず、クロージャは値意味論を
  壊すため）。他の脱出時間系（マンデルボックス等）は
  需要が出たら同じ形のプリミティブとして足す

合成と変形：

- `field_empty()`：どこでも +inf の空の場（union の単位元）
- `a + b` / `field_union(a, b)`：和集合。collect のマージも union
- `field_intersect(a, b)`：共通部分
- `field_subtract(a, b)`：a から b を削る（geometry 型に無い
  ブーリアンがここでは書ける）
- `field_smooth_union(a, b, k)`：滑らかな和集合（メタボール）。
  k はブレンド半径で、継ぎ目が最大 k/4 膨らむ。k <= 0 は通常の和。
  |a - b| >= k の支配域では小さい方の値そのものになり、
  空の場との合成は単位元になる（v0.73）
- `field_smooth_subtract(a, b, k)`：滑らかな差（くぼみ・眼窩等）
- `field_smooth_intersect(a, b, k)`：滑らかな共通部分
  （v1.05）。smax ブレンドで、交差の縁が内側に丸まる
  （材料が削れる側。継ぎ目で最大 k/4 だけ max を上回る）。
  smooth union が外へ膨らむのと双対。k <= 0 は通常の共通部分。
  |a - b| >= k の支配域では大きい方の値そのものになる
- `field_offset(f, r)`：r だけ膨張（r < 0 で収縮）。箱の角丸めにも
- `field_repeat(f, period: vec3)`：ドメイン繰り返し。
  成分 <= 0 の軸は繰り返さない。形が1セルに収まるときのみ厳密
- `m * f` / `field_transform(m, f)`：ドメイン変換。剛体＋一様
  スケールでは距離も厳密。非一様スケールでは符号は厳密だが
  距離は保守的な過小評価になる
- ドメイン変形（v1.06）：子を変形した点 q = φ(p) で評価する。
  符号は厳密、距離の大きさは再スケールせず φ のヤコビアンで
  歪む（勾配の長さにその歪みが出る）
  - `field_twist(f, rate)`：Y 軸ねじり。高さ y の断面が子の
    断面を `mat4_rotation_y(rate * y)` 回したものになる。
    半径と高さは保存され、体積も保存される。歪みは半径 r で
    最大 sqrt(1 + (rate * r)^2) のせん断
  - `field_bend(f, rate)`：X 軸を +Y へ（rate < 0 では -Y へ）
    曲げる。軸上では弧長保存で、子の点 (x, 0, z) は半径
    1/|rate| の円周上の角度 rate * x の位置に来る。rate = 0 は
    恒等。例えば X 軸方向の水平カプセルは、rate > 0 で
    両端が +Y 側へ持ち上がり、rate < 0 で両端が下がる
    アーチになる（中央は原点付近に残る。実験11）。
    曲げの内側では接線方向に ρ/R 倍（ρ は曲率中心から
    の距離、R = 1/|rate|）に距離が伸びる。曲率中心
    (0, 1/rate, z) は特異点で、勾配は零ベクトル
  - `field_mirror(f, normal: vec3)`：原点を通り normal を
    法線とする平面でのミラー折り畳み。法線は正規化され、
    零ベクトルは +X にフォールバックする。実効的な固体は
    子の保持側半分（dot(p, n) >= 0）とその鏡像で、折り畳み側
    にある子の材料は標本化されない（半分の形を保持側に
    作ること）。距離は厳密な SDF のまま

評価と抽出：

- `field_eval(f, point: vec3) -> f32`：その点での符号付き距離。
  既知点での検証（内部なら負）に使う
- `field_gradient(f, point: vec3) -> vec3`：その点での勾配
  （v1.05）。式木を解析的に微分したもので、有限差分の
  eps は無い。正規化はされていない：厳密な SDF では長さ1で、
  ブレンド内部や非一様スケール下では長さが圧縮される
  （その圧縮自体が情報）。表面法線が欲しい場合は
  `normalize(field_gradient(f, p))`。折れ目（CSG の継ぎ目・
  箱の辺）では決定的な劣勾配を返す：硬い CSG は勝った側の
  子（同点は左）、プリミティブは支配軸（同点は x、y、z の順）、
  方向が定まらない点（球の中心、空の場）は零ベクトル。
  表面への射影は Newton 法
  `p - field_eval(f, p) * g / dot(g, g)`（g は勾配）を
  fold で数回回す定型で書ける（examples/field_gradient.scene）。
  マンデルバルブの勾配は距離推定そのものの微分で、反復への
  自動微分（dz/dc のヤコビアンと dr の漸化式）で求める。
  推定は区分的にしか滑らかでない（脱出までの反復回数が
  境界で変わり、球面冪は極軸上で微分可能でない）ため、
  そういう点では取った分岐の微分を返す決定的な劣勾配になる
  費用は式木の走査で、union／subtract／smooth union／
  smooth subtract は下界で負け側を枝刈りするが、intersect 系は
  上界メタデータが無いため両子を評価する
- `field_to_geometry(f, min: vec3, max: vec3, cells) -> geometry`：
  [min, max] の箱をグリッド評価してメッシュ抽出（マーチング
  テトラ）。cells は最長軸の分割数（丸めて [1, 192] にクランプ、
  他軸は比例分割）。抽出範囲は明示引数で、場が無限（平面・
  繰り返し）でも有限の箱で切れる。表面が箱を横切るとそこで
  開いたメッシュになるので、形を余裕を持って含む箱にして
  `geometry_closed` で検証すること。細部は cells の解像度に
  縛られる（細い部分は溶ける）。退化した箱（extent <= 0）は
  空メッシュ
- `field_to_geometry_adaptive(f, min: vec3, max: vec3, cells,
  tolerance) -> geometry`：適応的抽出（v1.08）。表面近傍だけ
  八分木で細分化し、整合四面体メッシュをマーチングする。
  cells は最長軸の**最細**分割数（丸めて [1, 1024] に
  クランプ。他軸は比例し、最細セルがほぼ立方になるよう
  基礎グリッドと深さに分解されるため、2の冪でない cells
  では最細分割数は近似）。tolerance <= 0 では表面帯の中は
  最細まで細分化し、立方の箱では一様抽出と同じメッシュに
  なる。tolerance > 0 では、セル中心の接平面が角の値を
  tolerance 以内で予測できる平坦な領域で細分化を止める。
  tolerance は細分化の基準であって誤差の保証ではない
  （メッシュのずれは四面体補間にも依存する）。面数予算に
  合わせる調整では、まず tolerance を動かし、`--summary` の
  由来パス別面数で内訳を見るのが定型（実験11：崖の場は
  cells 160 / tolerance 0.006 で約296k面、cells 72 /
  tolerance 0.08 で84,950面。ただし鋭い稜線やフラクタル
  表面では tolerance を上げても面数が素直に減らない場合が
  ある）。決定的で、表面が箱を横切らない限り閉性は
  構成上保たれる。抽出箱が表面を切った場合は
  `geometry_open_axis_mask(mesh, min, max)` が切れた軸の
  面を名指しし、`geometry_open_bounds_min/max` が開口の
  位置を返す（v1.10）。複数の抽出をマージする場合は
  `geometry_filter_path` と合成して部品ごとに読む
  （麓の岩塊のような突出部が箱を僅かに超える形が典型。
  実験11）。細分化は
  距離帯をたどるため、粗いセルより小さい特徴も拾うが、
  値が距離を大きく過大評価する場では帯の外の細部を
  見落としうる。退化した箱は空メッシュ

```text
// メタボール：2つの球を滑らかに融合して抽出
let blob = field_smooth_union(
  mat4_translation(vec3(-0.6, 0.0, 0.0)) * field_sphere(0.8),
  mat4_translation(vec3(0.6, 0.0, 0.0)) * field_sphere(0.8), 0.5);
let mesh = field_to_geometry(blob, vec3(-1.8, -1.2, -1.2),
                             vec3(1.8, 1.2, 1.2), 64.0);
assert "blob is closed" geometry_closed(mesh);
geometry "blob" mesh;
```

- `field_to_geometry_face_estimate(f, min, max, cells)` /
  `field_to_geometry_adaptive_face_estimate(f, min, max,
  cells, tolerance)`：対応する抽出の面数の事前見積もり
  （v1.10）。cells を32以下に落とした粗い抽出を面数だけ
  数える形（ジオメトリは作らない）で実行し、表面積則
  （面数は解像度の2乗で増える）でスケールする。適応版は
  tolerance も解像度比の2乗でスケールし、probe が対象と
  同じ細分化の止まり方をする（平坦判定は接平面の予測
  誤差〜曲率×h²と tolerance の比較なので、tolerance を
  h²に比例させると止まる場所が比例的に揃う）。cells が
  32以下では probe が抽出そのものになり見積もりは正確。
  費用は probe の標本化で、一様版は cells 160 の抽出の
  約1/100の標本数、適応版は対象の面数のおおよそ
  (32/cells)² の標本数。**見積もりであって上限ではない**：
  probe セル（範囲/32）より小さい特徴は見落としうるし、
  フラクタル表面は面積則より速く増える。実測（見積もり/
  実際）：球一様 cells 128 で274,560/273,336、球適応
  tol 0.005 で17,280/17,160、ブロブ適応 tol 0.005 で
  36,832/33,876、実験11の崖 cells 72 / tol 0.08 で
  78,945/84,950（-7%）、同 cells 160 / tol 0.006 で
  531,000/約296,000（1.8倍過大）、実例の岩 cells 96 で
  tol 0.01〜0.09 の範囲で0.51〜1.7倍。マンデルバルブ
  cells 128 / tol 0.02 は61,408/481,256 と数倍過小になる
  （自己相似表面では曲率がスケールで変わり、tolerance を
  スケールした probe が対象よりずっと平坦に見える）。
  定型は、見積もりに対して cells / tolerance を反復して
  予算の下に置き、抽出は1回だけ行い、予算の判定自体は
  正確な `geometry_face_count` の assert で行うこと
- `field_to_splats(f, min: vec3, max: vec3, cells, size, opacity,
  color: vec3) -> splats`：場の表面をガウシアン集合として標本化
  する（v0.30）。cells は field_to_geometry と同じ。表面を横切る
  グリッドセルごとに1スプラットで、位置はセルの辺交点平均を
  勾配方向に射影して表面上に置く（決定的、乱数なし）。個数は
  表面積÷セル面面積程度で、cells を倍にすると約4倍。共分散は
  接平面ディスク（接方向σ = size、法線方向σ = size/4、法線は
  勾配）。`size <= 0` は最長軸のセル間隔（隣同士が1σで重なる）。
  opacity・color は一様（位置依存の色は、場を半空間で切って
  別々に標本化してマージする等、合成で書く）。箱内に表面が
  無い・退化した箱では空集合

`field_bounds` クエリは無い（場は無限になり得るため）。寸法は
抽出したメッシュの `geometry_bounds_min/max` で測る。

評価は内部で加速される（v0.73：clamp窓の伝播と固体ボックス
下界による枝刈り、大きなunionのBVH）。結果は非加速評価と
バイト一致する正確な加速で、著者が指定することは無い。
大きなunion（collectで積んだ多数の部品を削る等）や
Mengerスポンジ級の式木でも抽出が実用時間に収まる。
`DCC_FIELD_NO_ACCEL=1` で非加速経路に倒せる（検証用）。

### 反復展開（フラクタル、v0.61）

コンパウンド呼び出しは DAG 必須で再帰は書けないため、
フラクタルは **fold による反復展開**で書く。状態は現在の
フロンティア（枝先フレーム列・セル中心列・場＋保持セル中心列）
で、各ステップが全フロンティア要素を子に展開し、新しい部品を
蓄積集合へマージする。深さは通常の i32 パラメータで、部品数は
分岐数から理論値通り増える（assert で固定できる）。ばらつきが
要る場合は乱数ではなく世代・添字の決定的ハッシュ
（`sin(k * 12.9898 + gen * 78.233)` 等）で作り、再現性を保つ。
子要素の列挙は配列の配列が無いため、`collect k in range(2 * n)`
のように平坦化して `k / 2` と `k % 2` で親と子番号を取り出す
のが定型。世代の区別は由来パス `gen/<g>/...` で付ける。

`lib/fractal.scene` に3種ある：`fractal_tree`（枝分かれする木、
部品数 2^(depth+1)-1）、`sierpinski_tetra`（シェルピンスキー
四面体、4^depth セル）、`menger_sponge`（field の CSG 反復、
体積比 (20/27)^depth）。実例は `examples/fractal_tree.scene` と
`examples/fractal_sierpinski.scene`。評価自体は最終部品数に
線形で速い（実測は DESIGN v0.61）が、数値出力は部品あたり
約250バイト、レンダラは数千部品で数十秒かかる。マンデル
バルブ的な場は v1.07 で `field_mandelbulb(power, iterations)`
として書けるようになった（脱出時間の距離推定を返す
パラメータ化プリミティブ。著者定義の任意距離関数は
引き続き無い。上記 field の節参照）。

### パラメータ妥当範囲の検証（v0.43）

コンパウンド本体に `require "ラベル" bool式;` と書くと、その
コンパウンドの**前提条件**（呼び出し側の義務）になる。

```text
compound stairs(steps: f32, total_h: f32, width: f32, tread_d: f32)
    -> (...) {
  require "steps >= 1" steps >= 1.0;
  require "total_h > 0" total_h > 0.0;
  ...
}
```

- 成立している間は**無音**。何回呼ばれても（collect のグリッド、
  フレーム列）正常系の数値出力は変わらない。
- 破れると `require FAIL stairs "steps >= 1": 0 >= 1 is false`
  のように、コンパウンド名・ラベル・（最上位が比較式なら）両辺の
  値付きで1行出て、assert 失敗と同じく終了コードが非ゼロになる。
  評価は止まらず決定的に続く（壊れた結果も一緒に出る）。
  同じ require 箇所の失敗は1実行につき1行だけ（最初に破れた
  値が表示される）。ラベルは省略可（その場合は `line=N`）。
- 単一ポートの範囲だけでなく、パラメータ間の制約
  （`require "opening < width" opening < width;`）も書ける。
  let 束縛の後にも置けるので、導出値に対する条件も書ける。
- `require` はコンパウンド専用（scene ではエラー。scene の検証は
  `assert`）。逆に assert は scene 専用のまま。
- **valid ポートとの使い分け**：require は「破れたら呼び出し側の
  バグ」という硬い前提条件。対して `valid: bool` 出力ポートは
  妥当性をデータとして返し、呼び出し側が検査・回復できる柔らかい
  妥当性（例：lib/wall.scene は開口をクランプして valid=false を
  返す設計なので、require は付けていない）。どちらでもない
  コメントだけの範囲記述は避けること（実験4で担当により
  valid ポート自作／コメントのみ、とばらついたのが動機）。

### scene 文

- `instance 式;`：mat4 なら単一インスタンス（名前なし）、
  instances なら全要素を形状名付きで出力。
- `instance "名前" 式;`：mat4 に名前を付けて出力
  （instances 値への命名は禁止。形状名は値が運ぶ）。
- `instanced 式 with 式;`：instances 値と prototypes 表を
  共有表現で出力（v0.98、上記プロトタイプ束縛）。`instanced` と
  `with` は文脈キーワード（変数名としても使える）。
  第1式が mat4 / geometry 等、第2式が prototypes でない場合は
  代替形を示すエラーになる。
- `splats 式;`：splats 値の全要素を出力（`splat` 行）。
  instances/mat4 を渡すとエラー（`instance` 文を使うこと。
  逆も同様）。
- `geometry 式;` / `geometry "名前" 式;`：geometry 値を出力
  （ヘッダ＋vertex/face 行）。名前は形状名と同じ文字規則
  （英数字・`_`・`.`・`-`、空白禁止）。他の型を渡すとエラー。
- `output 式;`：f32 / i32 / bool / vec3 / mat4 / shape / path の
  値を出力（検証用）。shape は `output shape <名前>`、path は
  `output path <パス>` 行になる。名前付き形
  `output "名前" 式;`（v1.25）は `output <名前> <型> ...` 行に
  なり、ホスト（数値探索・プラグイン）が位置でなく名前で
  値を読める。名前は識別子形（英数字・`_`・`.`・`-`）で、
  型名（f32 等）は予約され使えない。単独の文字列は従来通り
  shape/path 値の出力。制約違反や誤差の大きさを名前付きで
  公開するのが数値探索（下記）の前提になる。
- `assert 式;` / `assert "ラベル" 式;`：bool 式。ラベル付きでは
  出力に行番号ではなくラベルが出る（編集で変わらず差分ノイズに
  ならない）。式が f32 の比較（`==` `<` 等）の場合、失敗時に
  両辺の値が表示される。数値の近似比較は許容誤差を明示して書く：
  `assert "top height" abs(x - expected) < 0.0001;`
  失敗すると例えば
  `assert FAIL "top height": 0.034 < 0.0001 is false` と出る
  （左辺が実際の誤差の大きさ）。最上位が比較式でない場合
  （`&&` 連鎖等）は値が出ないため、全体寸法のような複合条件は
  辺ごとに assert を分けるか、失敗時に `--summary` の bounds を
  見ること（実験6で確認）。
- `note "キー" "テキスト";` / `note "対象パス" "キー" "テキスト";`：
  意味的注釈（v0.39、下記「意味的注釈」）。

### 意味的注釈（v0.39）

検証できない制作意図（この壁側が窓、この椅子は来客用、ここは
店員通路）を、コメントではなく機械可読な形でシーンに残す文。
assert が検証可能な意図を保持するのに対し、note は検証不能な
意図を保持する。実験2で「窓側はどちらか」等の曖昧さが、意図が
書かれていないことから生じたのが動機。

```text
note "window_side" "the -Z back wall has the window";
note "staff_passage" "keep the gap between counter and table clear";
note "chairs/chair1" "role" "guest chair";
```

- 2文字列の形はシーン全体への注釈、3文字列の形は対象（由来パス）
  への注釈。対象は出力される完全な由来パス（例
  `"cafe/table1"`。scene 側で付けた prefix を含む形）を書くのが
  定型（実在チェックはしない：注釈は評価に影響せず、対象の
  有無で意味が変わるべきではないため。綴りは著者の責任）。
- キーと対象はコンパイル時シンボル（文字列型は導入しない）。
  キーは英字/`_` 始まりで英数字・`_`・`.`・`-`、対象は由来パスと
  同じ文法。テキストは自由な文字列リテラル（日本語可。引用符と
  改行は含められない）。空テキストはエラー。
- 同じ（対象、キー）の注釈は1つだけ。重複はエラー（後勝ちに
  すると意図が曖昧になるため。テキストを統合するかキーを分ける）。
- note は scene 専用文（コンパウンド本体には書けない：注釈は
  シーン側の意図で、コンパウンドは純粋な値関数のまま）。
  `for` 本体にも書けるが、文字列リテラルのみなので各反復で
  同じ注釈が出る（--summary では重複排除される）。
- 評価結果には影響しない。出力では文の位置に
  `note [対象] キー "テキスト"` 行が出て（テキストは
  バックスラッシュエスケープ付き二重引用符）、`--summary` の
  末尾に重複排除した `summary note ...` 行が付く。注釈が無い
  シーンの出力は従来通り。`tools/diff_scenes.py` は
  note-added / note-removed / note-changed として注釈の変更を
  報告する（部品が動いていなくても意図の編集は差分になる）。
- USD等のエクスポータは現時点では注釈を運ばない（数値出力が正）。

実例は `examples/materials.scene`（カフェ風シーンに窓側・
店員通路・来客用椅子等の注釈）。

### 推奨カメラ・日照・空（view note規約、v1.23）

シーンの提示意図（どの角度から見るのがよいか、太陽は
どちらから差すか、空は何色か）を、予約キーを持つ note で
宣言する。言語文ではなく note 規約で、評価結果・部品配置・
assert には影響しない。レンダラとプレビューが読み、
明示フラグが常に優先する。

```text
note "view.camera" "azimuth=30 elevation=19 distance=36 target=0,2.5,0";
note "view.sun" "azimuth=-55 elevation=32 color=1.25,1.0,0.78 ambient=0.32,0.38,0.5";
note "view.sky" "top=0.3,0.45,0.7 bottom=0.72,0.74,0.76";
```

- 値は空白区切りの `name=value` 列。各フィールドは任意だが
  少なくとも1つ要る。対象付き note（由来パス指定）は
  view note ではない。
- `view.camera`：`azimuth` / `elevation`（度。方位0は
  +Z 側から注視点を見る向き、正で視点が +X 側へ回る。
  仰角は視点の高さ角、[-90, 90]）、`distance`（注視点
  からの距離、メートル、> 0。省略時は全体が収まる距離）、
  `target`（注視点 `x,y,z`。省略時はシーン中心）、
  `fov`（垂直画角、度、(0, 180)）。
- `view.sun`：`azimuth` / `elevation`（太陽への方向。
  カメラと同じ方位・仰角規約。両方書いたときだけ方向が
  決まる）、`color`（太陽光の線形RGB）、`ambient`
  （半球環境色の空側）、`ground`（同・地面側）。
  時刻そのものは持たない。夕方なら低い仰角と暖色を
  直接書く。
- `view.sky`：`top` / `bottom`（背景グラデーションの
  上下色、線形RGB）。空ドームの造形（雲・太陽円盤）は
  含まない。
- 解釈は厳密：未知の `view.*` キー、未知フィールド、
  重複フィールド、数値でない値、範囲外は道具側の
  エラーになる（綴りミスが黙って無視されないため）。
  同じ note が for 本体やフレーム列で繰り返し出る場合は
  同一内容なら畳まれ、矛盾すればエラー。
- 優先順位は明示フラグ ＞ view note ＞ 固定既定値
  （カメラ方位35度・仰角24度・fov 40度、固定照明・
  背景色）。`tools/render.py --no-view-notes` と
  `tools/preview_iso.py --no-view-notes` /
  `tools/preview_gif.py --no-view-notes` で宣言ごと
  無視できる。view note の無いシーンのレンダ／
  プレビューは従来とバイト同一。
- プレビュー（preview_iso / preview_gif）は `view.sun` の
  方向と `view.sky` の背景色（地平側 `bottom`、無ければ
  `top` の単色）だけを読む。`view.camera` は適用しない
  （固定アイソメトリック投影が検証ビューの意味のため）。
- 書き出し（USD/glTF/OBJ/PLY）へは運ばない。値は
  リテラル列で、シーンパラメータには連動しない。

実例は `experiments/exp_n_street_corner.scene`（街角。
夕方の太陽と空色、推奨カメラ）。

### 材質シェーダ指定（material.shader note規約、v1.35）

位置→色の手続き材質（木目・石）を、生成時評価ではなく
表示側でフラグメント単位に評価させる指定を、予約キー
`material.shader` の note でシーン側に宣言する（v1.21 の
試作ではプレイグラウンド生成フラグに住んでいた指定の
置き場所を、v1.23 view note 規約の前例に倣ってシーン側に
決めたもの）。評価結果・部品配置・assert には影響しない
提示意図で、数値出力・レンダラ・書き出しは平坦色のまま。
読むのはプレイグラウンド生成（tools/wasm/playground.py）で、
生成時に `--values-only` 評価の note 行から読む。

```text
note "shader/planks" "material.shader"
  "kind=wood freq=6 seed=3 dark=0.16,0.09,0.045 light=0.42,0.27,0.14";
note "stone/slabs" "material.shader"
  "kind=stone scale=2.5 seed=5 dark=0.08,0.08,0.09 light=0.55,0.54,0.52";
note "material.shader" "kind=stone shape=slab";
```

- 対象付き note の対象が由来パス接頭辞（セグメント境界で
  一致）。対象なし note は `shape=<形状名>` で形状名
  （完全名の末尾セグメント）指定。どちらか一方だけを書く。
- 値は空白区切りの `name=value` 列。`kind=` は必須で
  `wood`（lib/procedural の wood_factor。`freq` は X 方向の
  リング数/メートル）か `stone`（stone_factor：fbm の
  まだら＋中間値付近の暗い脈。`scale` は特徴数/メートル）。
  `seed`、`dark` / `light`（線形RGB、カンマ三つ組）は任意で
  パターンごとの既定値がある。種別に属さないフィールド
  （wood に `scale` 等）はエラー。
- 複数指定可。対象の異なる対象付き note はそのまま並び、
  対象なし指定を複数書く場合はキーにラベルを付ける
  （`material.shader.<ラベル>`）。接頭辞が重なれば最長
  接頭辞が勝ち、形状指定はパス指定が一致しない要素に
  だけ効く。同じ対象・同じ形状への矛盾する指定はエラー
  （同一内容の繰り返しは畳まれる）。
- 解釈は厳密（view note と同じ方針）：未知の `material.*`
  キー、未知フィールド、重複フィールド、数値でない値、
  範囲外（freq/scale <= 0、色成分 < 0）は道具側のエラー。
- 優先順位は明示フラグ ＞ note：`--material-shader
  <kind>:prefix=<パス>,...`（色はスラッシュ三つ組。
  `shape=` 形も可）は note を上書きして1指定だけにし、
  `--no-material-shader` は note を無視する。
- 整数格子ハッシュはランタイムと同一なので、要素中心では
  シェーダ色＝生成時材質色（f32 丸めの範囲）。Canvas 2D
  フォールバックは同じ式を面中心で評価する近似。値は
  リテラル列でシーンパラメータには連動しない。書き出し
  （USD/glTF/OBJ/PLY）へは運ばない。

実例は `examples/material_shader.scene`（木の床と石の段。
左半分が生成時評価、右半分が note 指定で、フラグ無しの
プレイグラウンド生成で両パターンが埋め込まれる）。

### 向き構築と接続座標系（v0.16）

部品の正面は +Z が慣習（椅子は背もたれが -Z）。向きは角度で
手計算せず、意図をそのまま書く：

- `mat4_look_at(eye, target, up)`：原点 eye、局所+Z が
  eye→target 方向、局所+Y が up に最も近い向きの正規直交
  フレーム。円周配置で中心を向かせるなら
  `mat4_look_at(pos, vec3(0.0, 0.0, 0.0), vec3(0.0, 1.0, 0.0))`
  で済み、ヨー角の導出は要らない。
- `mat4_facing(dir, up)`：原点0で局所+Z が dir 方向。向きだけ
  が要るとき用。dir は正規化される。
- 退化ケースは決定的にフォールバックし NaN にならない：
  dir が零（eye == target 含む）なら正面 +Z、up が dir と平行
  なら代替の上方向（dir がほぼ垂直なら +X、そうでなければ +Y）
  を使う。結果は常に proper な回転フレーム。

**接続座標系**：コンパウンドが「接続口」を mat4 の出力ポートで
返す慣習。接続口フレームは、原点が接続点（床レベル・中心線）、
局所+Z が進行方向（部品を出て次へ進む向き）、局所+Y が上。
階段系（stairs / stairs_by_height / stairs_l /
stairs_switchback）は `entry_frame`（初段鼻先）と `exit_frame`
（最上段の縁、床レベル）を返す。既存の arrival / arrival_dir
ポートは互換のため残る。

接続は `mat4_align(target_frame, local_frame)` 一つで書く。
返る変換 M は `M * local_frame == target_frame` を満たすので、
部品全体は `M * parts` で配置できる。何と何を接続するかは
著者が判断し、正確な座標変換は処理系が計算する。接続の一致は
配置後のフレームで assert できる：

```text
let s = stairs_by_height(2.16, 0.18, 1.0, 0.26);
let place = mat4_align(upper_floor_frame, s.exit_frame);
instance place * s.parts;
assert "exit meets upper floor"
  length(translation_of(place * s.exit_frame)
         - translation_of(upper_floor_frame)) < 0.0001;
```

実例は `examples/stairs_connect.scene`（高さ・ヨーの違う2つの
床に階段を接続し、床の高さパラメータ変更に段数と配置が追従
することを assert で検証）。

**接続フレーム型 `frame`（v0.60）**：接続口を型で守る最小形。
`frame` は剛体変換（原点＋正規直交軸、+Z 正面・+Y 上、メートル）
専用の型で、スケール・シアを含みうる一般の `mat4` とは暗黙に
混ざらない。スケール付き部品変換を接続ポートへ配線したり、
接続フレームを一般変換のスロットへ入れたりするとコンパイル
エラーになる（変換方法の案内付き）。

- 構築は `frame_identity()` / `frame_translation(v)` /
  `frame_rotation_x/y/z(angle)` / `frame_look_at(eye, target, up)` /
  `frame_facing(dir, up)` のみ。`frame_scale` や軸をそのまま
  置く `frame_basis` は無い（剛体でない値が作れてしまうため）。
- 合成は `frame * frame`、配置は `frame * parts`（instances /
  splats / geometry / field）、点変換は `frame * vec3`。
  接続は `frame_align(target, local) -> frame`
  （`M * local == target` となる剛体配置 M）。
- 読み出しは `frame_origin(f)` / `frame_axis_x/y/z(f)`。
  `translation_of(f)` / `transform_point(f, v)` /
  `transform_dir(f, v)` も frame を受ける。
- 変換は明示のみ：`frame_of(m: mat4) -> frame` は正規直交化する
  （正面 +Z 軸が勝ち、+Y は再導出。スケール・シアは捨てる。
  退化軸は look_at と同じ決定的フォールバック）。
  `mat4_of(f: frame) -> mat4` は行列を取り出す。
- 既存 lib の接続ポート（階段の `entry_frame` / `exit_frame` 等）
  は互換のため `mat4` のまま。新規コンパウンドの接続ポートは
  `frame` で宣言し、既存 lib との境界では `frame_of(...)` で
  包むのが定型（実例 `examples/frames.scene`）。
- `frame[]`、fold 状態、キーフレームの frame 版は無い。
  どの空間（局所／ワールド）に属するかも型には入っていない。
  長さはメートル・角度はラジアンの慣習で、単位の型付けは無い。

**回転の値 `quat`（v1.04）**：単位クォータニオン
（x, y, z, w）を著者が値として保持する型。キーフレーム補間
（v0.28/v0.40）がランタイム内部で使ってきた slerp / log 写像を
公開したもので、回転ブレンド（log クォータニオンスプライン、
2つのモーションの混合、角速度の制限等）をシーンコードで
書ける。`frame` が構築で剛体なのと同じく、quat は構築で
単位：成分を直接書く構築子は無く、すべての値は下記の
構築・演算から生まれて単位に保たれる（積は再正規化する）。

- 構築：`quat_identity()`、`quat_axis_angle(axis, angle)`
  （軸は正規化される。零軸は単位回転にフォールバックし
  NaN にならない）、`quat_exp(v)`（回転ベクトル axis×angle
  から）、`quat_of_mat4(m)` / `quat_of_frame(f)`（回転部分の
  抽出。平行移動・スケールは捨て、鏡像は x スケール符号に
  畳み、せん断は落ちる。符号は w >= 0 に正規化される）。
- 合成は `a * b`（b を先に適用、mat4 と同じ順序）、方向の
  回転は `q * v`。逆回転は `quat_inverse(q)`（単位なので
  共役そのもの）。`quat_normalize(q)` は数値ドリフトの
  掃除用（零クォータニオンは単位回転になるが、構築で単位が
  保証されるため通常は要らない）。
- 補間：`quat_slerp(a, b, u)` は最短弧 slerp（キーフレーム
  内部のものと同一）。u はクランプしない（外挿は同じ弧の
  延長。`lerp` と同じ扱い）。
- log / exp：`quat_log(q) -> vec3` は回転ベクトル
  （axis×angle、最短弧で角度は [0, pi]）。a の物体座標系で
  見た相対回転は `quat_log(quat_inverse(a) * b)` で、これが
  log クォータニオンブレンドの部品になる。`quat_exp` は
  その逆写像。
- 変換は明示のみ：`mat4_of(q) -> mat4`（回転行列）、
  `frame_of(q) -> frame`（原点0の回転フレーム）。
  `quat * mat4` 等の混合は型エラー（案内付き）。
- q と -q は同じ回転（2重被覆）。成分 `.x` `.y` `.z` `.w` は
  読めるが、`==` / `!=` と単項 `-` は無い。回転同士の近さは
  角度 `length(quat_log(quat_inverse(a) * b))` で測るのが定型。
- ポート・let・if の枝・fold 状態（checkpoint キャッシュ
  含む、16バイトで直列化）で受け渡せる。角速度の積分は
  `state * quat_exp(omega * dt)` の fold で書く。
  キー姿勢列は `quat[]`（v1.16）に保持でき、
  `keyframe_quat` / `_smooth` / `_catmull` で補間する
  （上記「キーフレーム／カーブ補間」）。`quat[]` は配列の
  通常の操作（リテラル・添字・連結・collect・ポート・
  fold 状態と checkpoint・捕捉パラメータ）が全部使える。
- `output q;` は `output quat x y z w` 行を出す。

実例は `examples/quat_motion.scene`（4つの姿勢キーを巡る
機体。左は log 写像の角速度接線＋球面 Bézier をシーンコードで
書いた squad 補間、右は区間ごとの素の slerp。両者とも全キーを
正確に通り、角速度の連続性はキー前後の log 写像の有限差分で
assert する。実測ではキーでの角速度の跳びが squad 0.049 rad/s
対 slerp 1.98 rad/s）。

### シーン引数（v0.64）

評価時刻以外の外部入力は、シーン署名に型付きで宣言する：

```text
scene(t: f32,
      seat_w: f32 = 0.45 in [0.25, 0.8],
      steps: i32 = 12 in [1, 40],
      tint: vec3 = vec3(0.8, 0.25, 0.2),
      with_back: bool = true) {
  // seat_w 等は通常の型付き入力として scene 内で使える
}
```

- 先頭の既定値なし `f32` パラメータだけが評価時刻（従来の
  `scene(t: f32)`。名前は任意）。時刻が要らなければ省略でき、
  その場合は先頭から通常のシーン引数を書く。既定値付きの
  `t: f32 = 0.5` は時刻ではなく通常の引数で、`--time` では
  変わらない。
- 型は `f32` / `i32` / `bool` / `vec3` のみ。`mat4` や
  `instances` 等の構築値はシーン内で作る。
- **リテラル既定値は必須**。コンパウンドポートの
  「デフォルト無し」（v0.18、呼び出し箇所がテキスト内にあり
  そこで値が決まるべき）とは境界が違う：シーンの呼び出し側は
  ホストで、既定値が「ホストが何も渡さないときのシーン」を
  決める。既定値はリテラルのみ（数値・`true`/`false`・
  `vec3(x, y, z)` / `vec3(s)`）で、式は書けない。宣言は
  ホストが読むメタデータだからである。
- 任意の範囲 `in [lo, hi]`（f32/i32 のみ、既定値を含むこと）は
  ホスト UI のスライダ範囲であると同時に、渡された値の検証
  境界。範囲外・型違い・未宣言名の値はエラーで、黙って
  クランプしない（配列添字と同じ規約）。範囲の内側の意味的
  妥当性（パラメータ間の制約等）は従来通り `require` /
  `assert` が守る。
- CLI：`--param name=value`（繰り返し可、vec3 は `x,y,z`、
  bool は `true`/`false`/`1`/`0`。同じ名前の繰り返しは
  `--time` と同じく最後が勝つ）と `--list-params`
  （メタデータを1行1引数で表示して評価せず終了）：

```text
$ python3 dcc.py run examples/scene_params.scene --list-params
param seat_w f32 default 0.45 range 0.25 0.8
param steps i32 default 12 range 1 40
param tint vec3 default 0.8 0.25 0.2
param with_back bool default true
$ python3 dcc.py run examples/scene_params.scene \
    --param seat_w=0.7 --param steps=16 --param with_back=false
```

- ホスト（Wasm プレイグラウンド／プラグイン）向けには同じ
  メタデータと検証を export 関数で出す：`dcc_param_count()`、
  `dcc_param_name(i)`、`dcc_param_type(i)`（0 f32 / 1 i32 /
  2 bool / 3 vec3）、`dcc_param_default(i, component)`、
  `dcc_param_has_range(i)`、`dcc_param_range_lo/hi(i)`、
  `dcc_set_param(i, x, y, z)`（検証付き、成功0・失敗-1）、
  `dcc_eval(t)`（現在の値で1回評価。assert/require の数と
  出力記録・アリーナ世代を毎回リセットするので、値を変えて
  再評価できる。戻り値は assert/require 失敗で1）。
  Wasm モジュールはこれらを export する（`tools/wasm/`）。
  出力は従来通り数値テキスト行で、構造化された受け渡しは
  別判断（DESIGN v0.63）。
- シーン引数は fold の捕捉パラメータとして checkpoint
  キャッシュキーに入る（値を変えれば自動でミスになる）。
  実例は `examples/scene_params.scene`（椅子＋階段）。

### 時間（アニメーション）

`scene(t: f32) { ... }` と書くと t が評価時刻（秒想定）。
コンパウンドへは通常の f32 引数として渡す。静的シーン
（`scene { ... }`）は時刻指定を受けても無視する。

時刻→値の補間はキーフレーム組み込み（v0.28、上記
「キーフレーム／カーブ補間」）で書く：`keyframe_mat4_smooth`
等に時刻列・値列・t を渡す。

閉形式で書けない運動は、固定刻み dt の状態遷移を fold で回す：

```text
compound double_pendulum_at(t: f32, ...) -> (...) {
  let dt = 0.004166667;
  let steps = max(0.0, floor(t / dt + 0.001));
  let s = fold i in range(steps)
      from double_pendulum_state(theta10, 0.0, theta20, 0.0)
      as state checkpoint 240 {
    double_pendulum_step(state.theta1, state.omega1,
                         state.theta2, state.omega2, dt, ...)
  };
  // s が時刻 floor(t/dt)*dt の状態（ステップ間の補間はしない）
}
```

任意時刻の評価は素朴には開始から steps 回の遷移が要るが、
`checkpoint` 付き fold は途中状態をキャッシュする：同じプロセス内
では直前評価の最終状態も保持されるため、フレームを順に評価すると
各フレームは新しいステップだけ計算する。別プロセスでも
チェックポイント間隔ごとの状態がディスクキャッシュ
（環境変数 `DCC_SIM_CACHE_DIR`、既定 `build/sim-cache`）から
再利用される。キャッシュキーはプログラム内容・初期状態・本体が
捕捉するパラメータ値（dt 等）を含むので、プログラムやパラメータを
変えると自動で無効化される。配列状態（布のような vec3[] の束）
も同じくキャッシュされ、フレーム列評価は新しいステップだけを
計算する（v0.45）。`--sim-stats` で再計算ステップ数を
stderr に表示、`--no-sim-cache`（または環境変数
`DCC_SIM_CACHE=off`）でキャッシュを切って比較できる。
中間値のメモリは fold ステップとフレームの世代リセットで
有界に保たれ、`--arena-stats` でピーク使用量を表示できる。

## 組み込み関数

```text
vec3(x, y, z) -> vec3          vec3(s) -> vec3   // 全成分 s
dot(a, b) -> f32               cross(a, b) -> vec3
length(v) -> f32               normalize(v) -> vec3

mat4_identity() -> mat4
mat4_translation(v: vec3) -> mat4
mat4_scale(v: vec3) -> mat4
mat4_rotation_x(angle) / mat4_rotation_y(angle) / mat4_rotation_z(angle) -> mat4
mat4_basis(x_axis, y_axis, z_axis, origin) -> mat4
    // 3軸がそのまま列になる。正規化・直交化はしない
mat4_look_at(eye, target, up) -> mat4
    // 原点 eye、局所+Z が eye->target 方向（部品の正面は+Zが慣習）、
    // 局所+Y は up に最も近い向き。右手系の正規直交フレーム
mat4_facing(dir, up) -> mat4
    // 原点0、局所+Z が dir 方向。向きだけが要るとき用
    // 退化ケース（dir が零、up が dir と平行、eye == target）は
    // 決定的なフォールバックで NaN にならない（下記「接続座標系」）
mat4_align(target_frame, local_frame) -> mat4
    // M * local_frame == target_frame となる M。局所の接続口を
    // 目標の接続口に一致させる変換
frame_identity() -> frame
frame_translation(v: vec3) -> frame
frame_rotation_x(angle) / frame_rotation_y(angle) / frame_rotation_z(angle) -> frame
frame_look_at(eye, target, up) -> frame   // mat4_look_at の frame 版
frame_facing(dir, up) -> frame            // mat4_facing の frame 版
frame_align(target: frame, local: frame) -> frame
    // M * local == target となる剛体配置 M（v0.60）
frame_origin(f: frame) -> vec3
frame_axis_x(f) / frame_axis_y(f) / frame_axis_z(f) -> vec3
frame_of(m: mat4) -> frame
    // 正規直交化して接続フレームとして主張する（+Z が勝ち、
    // スケール・シアは捨てる）
mat4_of(f: frame) -> mat4
    // transform_point / transform_dir / translation_of は
    // frame も受ける
quat_identity() -> quat
quat_axis_angle(axis: vec3, angle: f32) -> quat
    // 軸は正規化される。零軸は単位回転（v1.04）
quat_of_mat4(m: mat4) -> quat
quat_of_frame(f: frame) -> quat
    // 回転部分の抽出。平行移動・スケールは捨て、鏡像は
    // x スケール符号に畳み、せん断は落ちる。符号は w >= 0
quat_inverse(q: quat) -> quat     // 逆回転（共役）
quat_normalize(q: quat) -> quat   // 零は単位回転になる
quat_slerp(a: quat, b: quat, u: f32) -> quat
    // 最短弧 slerp。u はクランプしない（外挿可）
quat_log(q: quat) -> vec3
    // 回転ベクトル axis*angle、最短弧で角度は [0, pi]。
    // 相対回転は quat_log(quat_inverse(a) * b)
quat_exp(v: vec3) -> quat         // 回転ベクトルから
mat4_of(q: quat) -> mat4          // 回転行列
frame_of(q: quat) -> frame        // 原点0の回転フレーム
    // 合成は a * b（b を先に適用）、方向の回転は q * v。
    // 成分は .x .y .z .w。== と単項 - は無い（q と -q は
    // 同じ回転）。近さは角度
    // length(quat_log(quat_inverse(a) * b)) で測る
mat4_transpose(m) -> mat4      mat4_inverse(m) -> mat4
transform_point(m, v) -> vec3  // 平行移動あり
transform_dir(m, v) -> vec3    // 平行移動なし（方向用）
translation_of(m) -> vec3      // 平行移動成分

sin cos tan asin acos sqrt abs floor ceil round : (f32) -> f32
atan2(y, x) pow(a, b) mod(a, b) min(a, b) max(a, b) : (f32, f32) -> f32
    // 超越関数（sin/cos/tan/asin/acos/atan2/pow）と mod は
    // ランタイム自前の実装（v0.83、double計算→float丸めで
    // 正しく丸める）で、ネイティブ／Wasmで同一の値を返す。
    // sqrt/abs/floor/ceil/round はIEEEで結果が一意な正確な演算
    // mod は剰余：符号は被除数に従う。mod(-1.0, 2.0) = -1.0。
    // 結果は正確な剰余（丸め誤差なし）
    // 非負の剰余が要る場合は入力を非負に保つこと
clamp(x, lo, hi) lerp(a, b, t) : (f32, f32, f32) -> f32
hash01(p: vec3, seed: f32) -> f32
    // 決定的ハッシュ（v0.62）。p を含む整数格子セル（成分ごと
    // floor）と seed（最近整数に丸め）のハッシュで [0, 1)。
    // 単位セル内では定数。細かいセルは p を拡大する。要素ごとの
    // 色むらには添字を座標として渡す：hash01(vec3(f32(i), 0, 0), seed)
noise_f32(p: vec3, seed: f32) -> f32
    // 値ノイズ（v0.62）。セルの8隅の hash01 を smoothstep 重みで
    // 三線形補間した連続関数で [0, 1]。格子点では hash01 と一致。
    // 特徴の大きさは p の拡大率で決める（p * 3 なら約 1/3 m）。
    // どちらも状態・乱数なしで、同じ (p, seed) は毎回同じ値。
    // 非有限入力は 0
i32(x: f32) -> i32    // 0方向切り捨て。NaN/inf/範囲外は実行時エラー
f32(x: i32) -> f32    // 2^24 まで正確、それ以上は丸まる
abs(x) min(a, b) max(a, b) mod(a, b) clamp(x, lo, hi) : i32版もある
    // abs(-2147483648) はラップして -2147483648

instances_empty() -> instances
instances_one(name: shape, m: mat4) -> instances
    // 形状名はリテラルでも shape 値でもよい（v0.51）
instances_one_material(name: shape, m: mat4, color: vec3,
                       opacity: f32, roughness: f32
                       [, emissive: vec3]) -> instances
    // 材質付き単一要素（v0.37、発光 v0.57）。色は線形RGBで
    // [0,1]、発光は線形RGBで [0,100] クランプ（1超えは強度）
instances_material(a, color: vec3, opacity: f32,
                   roughness: f32[, emissive: vec3]) -> instances
    // 全要素に材質を一括設定（材質全体の置き換え。emissive
    // 省略時は発光ゼロ）
instances_color(a, color: vec3) -> instances
    // 色だけ設定（不透明度・粗さ・発光は保持、無ければ
    // 1 / 0.6 / ゼロ）
instances_emissive(a, emissive: vec3) -> instances
    // 発光だけ設定（v0.57。色・不透明度・粗さは保持、
    // 無ければ黒 / 1 / 0.6 の純粋な発光体）
instances_material_count(a) -> f32     // 明示材質を持つ要素数（v0.49）
instances_unmaterialed_count(a) -> f32 // 形状名色に落ちる要素数
instances_pathed_count(a) -> f32       // 由来パスを持つ要素数（v1.03）
instances_unpathed_count(a) -> f32     // 由来パスなし要素数
instances_emissive_count(a) -> f32     // 発光する要素数（v0.76）
instances_transparent_count(a) -> f32  // 不透明度1未満の要素数
instances_max_emissive(a) -> f32       // 発光成分の最大値（無ければ0）
instances_min_opacity(a) -> f32        // 不透明度の最小値（材質なし・空は1）
instances_to_geometry(a) -> geometry   // 箱部品をメッシュにベイク（v0.59）
instances_to_geometry(a, table: prototypes) -> geometry
    // 束縛された形状はプロトタイプ実体でベイク（v0.94）。
    // 未束縛は箱。プロトタイプは単位箱空間で造形する
prototypes_empty() -> prototypes       // 空の束縛表（v0.94）
prototypes_bind(table, name: shape, proto: geometry) -> prototypes
    // 形状名に実体を束縛（再束縛は置き換え、後が勝つ）
prototypes_bind_paint(table, name: shape, proto: geometry,
                      paint: path) -> prototypes
    // 部分塗り束縛（v1.02）。要素材質は内部パス paint 以下の
    // 面にだけ適用され、残りはプロトタイプ面材質を保持
prototypes_count(table) -> f32         // 束縛の個数
prototypes_has(table, name: shape) -> bool  // 束縛があるか
instances_merge(a, b) -> instances
instances_transform(m, a) -> instances
instances_count(a) -> f32
instances_prefix(a, path: path) -> instances   // 由来パスを前置
instances_prefix(a, path: path, index) -> instances
    // 番号セグメント付き（"path/<index>/..."、丸め＋クランプ）
    // パスはリテラルでも path 値でもよい（v0.52）
instances_prefix_numbered(a, stem: path, number) -> instances
    // 番号付き命名（v0.55）："chairs/chair" + 2 -> "chairs/chair2/..."
    // 番号は引数そのまま（1始まりは i + 1 と明示、丸め＋クランプ）
instances_filter_path(a, path: path) -> instances  // パス接頭辞で絞る
instances_without_path(a, path: path) -> instances // その補集合
instances_count_path(a, path: path) -> f32         // パス接頭辞の個数
instances_filter(a, name: shape) -> instances  // 形状名で絞った部分集合
instances_without(a, name: shape) -> instances // filterの補集合（除去）
instances_rename(a, from: shape, to: shape) -> instances
    // 形状名の付け替え（材質上書き）
instances_count_shape(a, name: shape) -> f32   // 形状名ごとの個数
instances_bounds_min(a) -> vec3                // AABB最小コーナー
instances_bounds_max(a) -> vec3                // AABB最大コーナー
instances_overlap(a, b) -> bool                // 部品ペアAABB干渉（接触は除く）
instances_penetration(a, b) -> f32             // 最深ペアの符号付き侵入量
instances_overlap_depth(a, b) -> vec3          // 最深ペアの軸ごと侵入量

splats_empty() -> splats
splats_one(pos, scale, rot, opacity, color) -> splats
    // vec3, vec3(σ), mat4(向き), f32(0..1), vec3(線形RGB)
splats_merge(a, b) -> splats
splats_transform(m, a) -> splats
splats_count(a) -> f32
splats_bounds_min(a) -> vec3                   // 位置±3σのAABB
splats_bounds_max(a) -> vec3

geometry_empty() -> geometry
geometry_merge(a, b) -> geometry
geometry_transform(m, a) -> geometry
geometry_material(g, color: vec3, opacity, roughness
                  [, emissive: vec3]) -> geometry
    // 全面に材質を設定（v0.38、発光 v0.57。emissive 省略時は
    // 発光ゼロ）
geometry_color(g, color: vec3) -> geometry
    // 色だけ設定（不透明度・粗さ・発光は保持、既定 1 / 0.6 / ゼロ）
geometry_emissive(g, emissive: vec3) -> geometry
    // 発光だけ設定（v0.57。色・不透明度・粗さは保持、
    // 既定 黒 / 1 / 0.6）
geometry_material_face_count(g) -> f32     // 材質スロットを持つ面数（v0.49）
geometry_unmaterialed_face_count(g) -> f32 // スロット -1 の面数
geometry_emissive_face_count(g) -> f32     // 発光する面数（v0.76）
geometry_transparent_face_count(g) -> f32  // 不透明度1未満の面数
geometry_max_emissive(g) -> f32            // 発光成分の最大値（無ければ0）
geometry_min_opacity(g) -> f32             // 不透明度の最小値（-1面・空は1）
geometry_prefix(g, path: path) -> geometry // 面グループ由来パスを前置（v0.75）
geometry_prefix(g, path: path, index) -> geometry
    // 番号セグメント付き（instances_prefix と同じ規約）
geometry_prefix_numbered(g, stem: path, number) -> geometry
    // 番号付き命名（"chairs/chair" + 2 -> "chairs/chair2/..."）
geometry_filter_path(g, path: path) -> geometry  // パス接頭辞で面を絞る
geometry_without_path(g, path: path) -> geometry // その補集合
geometry_count_path(g, path: path) -> f32        // パス接頭辞の面数
geometry_pathed_face_count(g) -> f32       // パスを持つ面数
geometry_unpathed_face_count(g) -> f32     // パスなし面数
geometry_penetration(a, b) -> f32
    // パスグループAABBプロキシの最深ペア侵入量（正=貫入、
    // 0=接触、負=離間、空は -inf。v0.75）
geometry_instances_penetration(g, parts) -> f32
    // グループAABB対 instances 箱AABB の同じ量
geometry_distance(a, b) -> f32
    // 表面同士の正確な最小距離（0以上、接触・交差で0、
    // 空は +inf。パス・材質は無視。v0.97）
geometry_intersects(a, b) -> bool
    // 正確な三角形交差判定（接触も真、空は偽。v0.97）
geometry_raycast_distance(g, origin: vec3, dir: vec3) -> f32
    // レイに最初に当たる表面までの距離（dir 正規化済み、
    // ミスは +inf。v1.24）
geometry_raycast_normal(g, origin: vec3, dir: vec3) -> vec3
    // ヒット面の幾何法線（ミスは零ベクトル）
geometry_raycast_path(g, origin: vec3, dir: vec3) -> path
    // ヒット面の由来パス（パスなし・ミスは空パス ""）
instances_raycast_distance(parts, origin: vec3, dir: vec3) -> f32
    // instances 版（単位箱として当たる）
instances_raycast_normal(parts, origin: vec3, dir: vec3) -> vec3
instances_raycast_path(parts, origin: vec3, dir: vec3) -> path
    // 要素の完全名（パス + "/" + 形状名、ミスは ""）
geometry_has_uv(g) -> bool                 // UV属性を持つか（v0.72）
geometry_uv_planar(g, scale) -> geometry   // uv=(x,z)*scale（v0.72）
geometry_uv_cylindrical(g, v_scale) -> geometry
    // u=atan2(z,x)/(2pi) in [0,1), v=-y*v_scale。継ぎ目頂点分割（v0.72/v0.89）
geometry_uv_spherical(g) -> geometry
    // 経緯度投影。uは円筒と同じ（継ぎ目分割込み）、v=acos(y/r)/pi in [0,1]（v0.87/v0.89）
geometry_uv_box(g, scale) -> geometry
    // 面ごとの支配軸投影。頂点は投影ごとに分割（v0.87）
geometry_uv_transform(g, su, sv, ou, ov) -> geometry
    // uv=uv*(su,sv)+(ou,ov)。UVなしは実行時エラー（v0.72）
geometry_weld(g, eps) -> geometry              // 位置量子化の溶接
geometry_vertex_count(g) -> f32
geometry_face_count(g) -> f32
geometry_bounds_min(g) -> vec3                 // 頂点AABB
geometry_bounds_max(g) -> vec3
geometry_volume(g) -> f32                      // 符号付き体積
geometry_closed(g) -> bool                     // 水密判定
geometry_component_count(g) -> f32             // 連結成分数（v1.10）
geometry_open_component_count(g) -> f32        // 開いた成分数
geometry_open_edge_count(g) -> f32             // 境界辺の数
geometry_nonmanifold_edge_count(g) -> f32      // 3面以上共有の辺の数
geometry_open_bounds_min(g) -> vec3            // 開いた辺のAABB
geometry_open_bounds_max(g) -> vec3
geometry_open_axis_mask(g, min: vec3, max: vec3) -> f32
    // 開いた辺が触れる箱の面のビットマスク
    // (1=min.x 2=max.x 4=min.y 8=max.y 16=min.z 32=max.z)
geometry_skin(g, weights: f32[], bones: mat4[]) -> geometry
    // 線形ブレンドスキニング。weights は頂点数*ボーン数の
    // フラット配列（正規化しない）、bones はバインドポーズ
    // からの相対変換（単位行列=バインドポーズ）
geometry_skin_weights(g, anchors: vec3[], radius) -> f32[]
    // アンカー距離減衰でウェイト生成（行は和1に正規化、
    // 半径外は最近傍アンカーに1）
geometry_box(size: vec3) -> geometry
geometry_rounded_box(size: vec3, radius, segments) -> geometry
    // 丸み付き箱（v0.69）。radius は [0, min(size)/2] に
    // クランプ、segments は四分円弧あたりの分割数 [1, 32]。
    // 面数最大 12*(2*segments+1)^2、水密
geometry_sphere(radius, segments, rings) -> geometry
geometry_cylinder(radius, height, segments) -> geometry
geometry_lathe_band(r_bottom, r_top, y_bottom, y_top, segments)
    -> geometry
geometry_disc(radius, segments) -> geometry    // +Y向きの扇
geometry_torus(path_r, tube_r, segments, tube_segments) -> geometry
geometry_helix_tube(path_r, tube_r, height, turns, segments, sides)
    -> geometry
geometry_extrude_polygon(sides, radius, height) -> geometry
geometry_extrude_star(points, outer_r, inner_r, height) -> geometry
geometry_extrude_profile(points: vec3[], height) -> geometry
    // arbitrary simple polygon (.x/.z plane), ear-clipped caps
geometry_lathe_profile(points: vec3[], segments) -> geometry
    // profile points (.x = radius, .y = height), bottom to top
geometry_lathe_shell(points: vec3[], segments, thickness)
    -> geometry
    // open lathe shell (v0.85): ends uncapped; thickness > 0
    // adds inward-offset inner surface + rims (closed solid);
    // faces carry "outer" / "inner" / "rim" provenance paths
geometry_sweep_tube(path: vec3[], radius, sides) -> geometry
    // capped tube along a polyline, parallel-transport frames
geometry_grid(positions: vec3[], cols: i32, rows: i32) -> geometry
    // row-major grid surface (cloth / heightfield, v0.44)

array_empty_f32() -> f32[]                     // empty arrays (v0.27)
array_empty_i32() -> i32[]
array_empty_vec3() -> vec3[]
array_empty_mat4() -> mat4[]
array_empty_quat() -> quat[]                   // key poses (v1.16)
array_len(a) -> f32                            // a: f32[]/i32[]/vec3[]/mat4[]/quat[]
vec3_array_separate(positions: vec3[], cols: i32, rows: i32,
                    min_dist) -> vec3[]
    // grid self-collision corrections (v0.54): Jacobi push-apart
    // vectors for non-neighbor pairs (|dc| <= 1, |dr| <= 1
    // excluded) closer than min_dist, half the overlap each
    // averaged over contact count; spatial-hash near-pair
    // search; min_dist <= 0 gives all-zero corrections; length
    // mismatch is a runtime error
vec3_array_separate_surface(positions: vec3[], cols: i32,
                            rows: i32, min_dist) -> vec3[]
    // point-triangle companion to vec3_array_separate
    // (v0.92): keep every particle min_dist away from the
    // non-neighbor grid triangles (same triangulation as
    // geometry_grid; triangles touching the particle's
    // |dc| <= 2, |dr| <= 2 neighborhood are excluded), so a
    // layer cannot sink between the other layer's particles.
    // Half the overlap to the particle, opposite half to the
    // triangle vertices by barycentric weights, Jacobi-
    // averaged over contact count; min_dist <= 0 gives
    // all-zero corrections; length mismatch is a runtime
    // error
vec3_array_min_separation(positions: vec3[], cols: i32,
                          rows: i32, cap) -> f32
    // smallest non-neighbor pair distance searched only up to
    // cap (cap itself when no pair is closer) (v0.54)
vec3_array_self_friction(positions: vec3[], prev: vec3[],
                         cols: i32, rows: i32,
                         contact_dist, coeff) -> vec3[]
    // grid self-friction prev corrections (v0.81): for
    // non-neighbor pairs closer than contact_dist, remove
    // coeff ([0, 1], clamped) of the relative tangential step
    // displacement (disp = pos - prev) between the pair,
    // half from each point, Jacobi-averaged over contact
    // count; returns corrections to add to prev (positions
    // untouched, momentum conserving per pair);
    // coeff <= 0 or contact_dist <= 0 gives all-zero
    // corrections; length mismatch is a runtime error

keyframe_f32(times: f32[], values: f32[], t) -> f32
keyframe_f32_smooth(times: f32[], values: f32[], t) -> f32
keyframe_f32_catmull(times: f32[], values: f32[], t) -> f32
keyframe_vec3(times: f32[], values: vec3[], t) -> vec3
keyframe_vec3_smooth(times: f32[], values: vec3[], t) -> vec3
keyframe_vec3_catmull(times: f32[], values: vec3[], t) -> vec3
keyframe_mat4(times: f32[], values: mat4[], t) -> mat4
keyframe_mat4_smooth(times: f32[], values: mat4[], t) -> mat4
keyframe_mat4_catmull(times: f32[], values: mat4[], t) -> mat4
keyframe_quat(times: f32[], values: quat[], t) -> quat
keyframe_quat_smooth(times: f32[], values: quat[], t) -> quat
keyframe_quat_catmull(times: f32[], values: quat[], t) -> quat
    // keyframe curves (v0.28): linear per segment, _smooth eases
    // the segment parameter with smoothstep, _catmull (v0.40) is
    // Catmull-Rom tangent interpolation (continuous velocity
    // through keys, may overshoot); mat4 keys decompose to
    // translation/rotation/scale, rotation slerps (spherical
    // Bezier with angular-velocity tangents for _catmull).
    // quat keys (v1.16) slerp directly: plain is constant
    // angular velocity per segment, _smooth has zero angular
    // velocity at keys, _catmull is the same spherical Bezier
    // as mat4's rotation part. t outside the key range clamps
    // to the end values

field_empty() -> field                         // +inf everywhere
field_merge(a, b) -> field                     // = field_union
field_transform(m, a) -> field
field_sphere(radius) -> field
field_box(size: vec3) -> field                 // full size
field_torus(path_r, tube_r) -> field           // axis Y
field_capsule(a: vec3, b: vec3, radius) -> field
field_cylinder(radius, height) -> field        // axis Y, capped
field_plane(normal: vec3, offset) -> field     // half-space
field_mandelbulb(power, iterations) -> field
    // escape-time distance estimate (v1.07), not an exact SDF;
    // power clamped [2, 16], iterations rounded/clamped [1, 64]
field_union(a, b) -> field
field_intersect(a, b) -> field
field_subtract(a, b) -> field
field_smooth_union(a, b, k) -> field           // metaball blend
field_smooth_subtract(a, b, k) -> field
field_smooth_intersect(a, b, k) -> field
    // smax blend; edge rounds inward, overshoot <= k/4
field_offset(f, r) -> field                    // grow / shrink
field_repeat(f, period: vec3) -> field         // <= 0 axis: no repeat
field_twist(f, rate) -> field                  // twist about Y (v1.06)
field_bend(f, rate) -> field                   // bend X toward +Y
field_mirror(f, normal: vec3) -> field         // mirror fold
field_eval(f, point: vec3) -> f32              // signed distance
field_gradient(f, point: vec3) -> vec3
    // analytic gradient, not normalized (length 1 for an exact
    // SDF); normalize() for the surface normal
field_to_geometry(f, min: vec3, max: vec3, cells) -> geometry
    // marching-tetrahedra extraction; cells = divisions along the
    // longest axis, clamped to [1, 192]
field_to_geometry_adaptive(f, min: vec3, max: vec3, cells,
                           tolerance) -> geometry
    // adaptive extraction (v1.08): octree refinement near the
    // surface; cells = finest divisions along the longest axis,
    // clamped to [1, 1024]; tolerance <= 0 refines the whole
    // surface band to the finest level, tolerance > 0 stops
    // where the surface is locally flat to that tolerance
    // (a refinement criterion, not an error bound)
field_to_geometry_face_estimate(f, min: vec3, max: vec3, cells)
    -> f32
    // 抽出面数の見積もり（v1.10）：cells 32以下のprobeを
    // 面積則でスケール。cells<=32で正確、上限ではない
field_to_geometry_adaptive_face_estimate(f, min: vec3, max: vec3,
                                         cells, tolerance) -> f32
    // 適応版（toleranceも解像度比の2乗でスケール）
field_to_splats(f, min: vec3, max: vec3, cells, size, opacity,
                color: vec3) -> splats
    // surface sampling: one tangent-disc splat per surface cell;
    // size = tangent sigma (<= 0 = cell spacing), normal sigma
    // size/4; uniform opacity/color; empty if no surface in box
```

回転の向き：右手系（軸の正方向を見て反時計回りが正）。
`mat4_rotation_y(tau / 4.0)` は +Z を +X へ回す、
`mat4_rotation_x(a)` は +Z を -Y 側へ（a > 0 で +Z の縁が
下がる。庇の前縁を下げるのは正の角度）、
`mat4_rotation_z(tau / 4.0)` は +X を +Y へ回す（実験13で
庇の傾き符号を間違えたため明記）。

## ライブラリ（lib/）

import して使う共通部品。パスは書くファイル基準
（examples/ からは `import "../lib/chair.scene";`）。

```text
// lib/segment.scene
compound segment_frame(a: vec3, b: vec3) -> (m: mat4, len: f32)
// a->b の配置フレーム（v1.17）。原点は中点、局所+Z が a->b 方向、
// 局所X は水平寄りの直交軸、Y = Z×X。箱セグメントと
// cylinder_between（lib/parts）の共通の基底構築で、殻・袖・
// 関節球を同じ基底に置くときも使う。mat4 であって frame 型
// ではない（剛体型が要れば frame_of で包む）。
// require: a != b
compound segment(a: vec3, b: vec3, w: f32, d: f32, extend: f32)
    -> (m: mat4, len: f32)
// a から b への箱セグメント。局所+Z が a->b 方向、断面 w（局所X）× d（局所Y）、
// 長さは extend だけ延長（継ぎ目用）。手すり・棒などに。
// require: w > 0、d > 0、extend >= 0、a != b（v0.43）

// lib/chair.scene — 13部品。原点は座面下の床中心、前面 +Z、背もたれ -Z。
// seat_h は座面中心の高さ（座面板の厚さ0.04、上面は seat_h+0.02）。
// 脚・背柱は座面端から0.02内側。付加部品の接合はこの値を基準に
compound chair(seat_w: f32, seat_d: f32, seat_h: f32, back_h: f32)
    -> (parts: instances)
    // require: seat_w/seat_d/seat_h > 0、back_h >= 0（v0.43）

// lib/desk.scene — 6部品。原点は天板下の床中心
compound desk(w: f32, d: f32, h: f32) -> (parts: instances)
    // require: w/d/h > 0（v0.43）

// lib/stairs.scene — 直線階段。原点は初段鼻先下の床、+Z へ上昇、幅はX中心。
// 最上段上面 y = total_h、総踏み面 run = steps * tread_d。部品数 4*steps+6
compound stairs(steps: f32, total_h: f32, width: f32, tread_d: f32)
    -> (parts: instances, top_y: f32, run: f32, angle: f32,
        entry_frame: mat4, exit_frame: mat4)
    // require: steps >= 1、total_h/width/tread_d > 0（v0.43）
compound stairs_by_height(total_h: f32, target_riser: f32,
                          width: f32, tread_d: f32)
    -> (parts: instances, steps: f32, top_y: f32,
        entry_frame: mat4, exit_frame: mat4)
    // 段数を round(total_h / target_riser) で導出。
    // require: total_h/target_riser/width/tread_d > 0（v0.43）

// lib/spiral_stairs.scene — 螺旋階段。中心柱はY軸上、初段は +X 中心。
// total_angle は steps 区間で累積する総回転角（正=右手系螺旋、負=左回り）。
// radius は外半径。部品数 4*steps+2
compound spiral_stairs(steps: f32, total_h: f32, radius: f32,
                       total_angle: f32, tread_w: f32, tread_d: f32)
    -> (parts: instances, top_y: f32, angle_step: f32,
        top_center: vec3, arrival: vec3)
    // require: steps >= 1、total_h/radius/tread_w/tread_d > 0、
    // total_angle != 0（v0.43）

// lib/landing_stairs.scene — 踊り場付き階段。部品数 4*(steps1+steps2)+17。
// 蹴上げ共有、踊り場高さ landing_y = steps1 * total_h/(steps1+steps2)
compound stairs_l(steps1: f32, steps2: f32, total_h: f32, width: f32,
                  tread_d: f32, landing_d: f32)
    -> (parts: instances, top_y: f32, landing_y: f32,
        arrival: vec3, arrival_dir: vec3,
        entry_frame: mat4, exit_frame: mat4)
    // L字：第1フライト +Z 上昇、踊り場、第2フライト +X 上昇
compound stairs_switchback(steps1: f32, steps2: f32, total_h: f32,
                           width: f32, tread_d: f32, landing_d: f32,
                           gap: f32)
    -> (parts: instances, top_y: f32, landing_y: f32,
        arrival: vec3, arrival_dir: vec3,
        entry_frame: mat4, exit_frame: mat4)
    // 折り返し：第2フライトは隣レーンを -Z 上昇。gap は吹き抜け幅

// lib/splats.scene — 手続き的ガウシアンの部品（決定的分布）
compound splat_sphere(radius: f32, count: f32, size: f32,
                      color_bottom: vec3, color_top: vec3,
                      opacity: f32)
    -> (parts: splats)
    // Fibonacci分布の球殻（接平面ディスク）、上下の色勾配。中心は原点
compound splat_blob(radii: vec3, count: f32, size: f32,
                    color: vec3, opacity: f32, seed: f32)
    -> (parts: splats)
    // 楕円体体積の柔らかい集合（葉・雲）。決定的ハッシュ標本、中心は原点
compound splat_tree(height: f32, foliage_count: f32, seed: f32)
    -> (parts: splats, top_y: f32)
    // 幹＋葉blob3つの様式化した木。基部が原点

// lib/geometry.scene — 手続き的メッシュの部品（v0.12）
compound vase(height: f32, r_base: f32, r_belly: f32, r_neck: f32,
              bands: f32, segments: f32)
    -> (parts: geometry, top_y: f32)
    // 回転体の花瓶。底 y=0、上 y=height、閉じた立体。
    // 頂点 (bands+1)*segments+2、面 2*segments*(bands+1)
compound column(height: f32, radius: f32, segments: f32)
    -> (parts: geometry, top_y: f32)
    // 円柱の軸＋箱の台座・柱頭（交差したまま重ねる）。底 y=0

// lib/field.scene — SDF／メタボールの部品（v0.13）
compound creature(s: f32, k: f32) -> (shape: field)
    // メタボール生物（+Z向き、足元 y≈0、耳先 y≈2.18*s）。
    // k はブレンド半径。抽出範囲は呼び出し側で決める
compound lattice(cell: f32, strut_r: f32) -> (shape: field)
    // 立方格子（無限に繰り返す場）。箱と intersect して有限化する

// lib/double_pendulum.scene — 数値積分の振り子（RK4、dt=1/240、
// checkpoint 240）。状態は出力ポートの束、step は純粋関数。
// 時刻 t の状態は floor(t/dt) ステップ後の状態（補間なし、t>=0）
compound pendulum_numeric_at(t: f32, length: f32, theta0: f32,
                             omega0: f32, pivot: vec3)
    -> (parts: instances, bob: vec3, theta: f32, omega: f32,
        energy: f32)
    // 単振り子の数値積分。energy は単位質量あたり
compound double_pendulum_at(t: f32, l1: f32, l2: f32,
                            m1: f32, m2: f32,
                            theta10: f32, omega10: f32,
                            theta20: f32, omega20: f32, pivot: vec3)
    -> (parts: instances, theta1: f32, omega1: f32,
        theta2: f32, omega2: f32, energy: f32,
        bob1: vec3, bob2: vec3)
    // 二重振り子。parts は rod1/bob1/rod2/bob2
compound double_pendulum_energy(theta1: f32, omega1: f32,
                                theta2: f32, omega2: f32,
                                l1: f32, l2: f32, m1: f32, m2: f32)
    -> (energy: f32)

// lib/cloth.scene — 布シミュレーション（v0.44、摩擦・曲げ
// v0.46、自己衝突 v0.54、風・自己摩擦 v0.81、周期定常状態
// v1.18）。格子質点＋
// 距離拘束（構造＋せん断＋曲げ）を Verlet＋Jacobi 射影で
// 解く純粋コンパウンド群。
// 状態は (pos, prev) の vec3[] の束で fold が進める。
// checkpoint 60 付き（v0.45）で、時刻 t の評価は近い
// キャッシュ状態から再開し、フレーム列は新しいステップ
// だけを積分する（結果は再開なしとビット一致）。
// ピン留めは pin_mode（0=なし、1=上辺全体、2=上辺両隅、
// 3=左辺全体＝旗の掲揚辺 v0.81）、
// 衝突は球1個（半径<=0で無効）と床平面 y>=floor_y。
// friction はクーロン摩擦係数 mu（>=0）。接触質点（球面・
// 床から2mm以内）の接線方向のステップ変位を最大
// mu*gravity*dt^2 だけ削る（上限以下は完全停止＝静止摩擦、
// 以上は mu*g で減速しながら滑る。静止・動摩擦は同一係数。
// 法線力は重力のみで近似する著者向けつまみ）。
// bend は [0,1] の曲げ剛性（2つ離れた質点間の距離拘束の
// 強さ。大きいほど張りがあって球に沿わず橋渡しし、
// ピン間の垂れも小さい。二面角拘束ではない）。
// thickness は自己衝突の最小質点間距離（>=0、v0.54）。
// 位相的隣接（|dc|<=1 かつ |dr|<=1）を除く質点対が
// thickness より近いと、各射影反復で vec3_array_separate
// の分離補正（重なりの半分ずつ、接触数で平均）を加える。
// 連続衝突判定の最小形（v0.92）：質点対だけでは、横に
// thickness 程度ずれた層が相手の質点の隙間から沈む
// （質点対は満たしたまま面を跨ぐ）ため、
// vec3_array_separate_surface で質点を非隣接三角形からも
// thickness 離す（射影反復の最初と最後のみ。毎回だと
// 費用が約3倍）。あわせて cloth_step は自動サブステップ
// する：最大ステップ変位から、サブステップ変位が
// thickness/4 以下になる最小の分割数 k（上限8）を決め、
// dt/k・damping/k で k 回回す。相対変位は thickness/2
// 未満に収まり、三角形周りの 2*thickness の捕捉帯を
// 1サブステップで飛び越えられない。k は状態の純粋関数
// なので軌跡は t の純粋関数のまま。遅い布（変位
// thickness/4 以下）と thickness=0 は k=1。上限を超える
// 速度（変位 2*thickness/ステップ超）ではすり抜けうる。
// 辺同士の接触は扱わない。
// self_friction は [0,1] の自己摩擦（v0.81、thickness>0
// 必須）。接触する層同士（thickness+2mm 以内の非隣接対）の
// 相対接線ステップ変位をその割合だけ削る速度編集で、
// 位置と分離保証は触らない。1 で層が貼り付き、0 で自由に
// 滑る（v0.80 以前の挙動）。
// wind は定常風の速度ベクトル（m/s）、wind_drag は >=0 の
// 圧力抗力係数（1/m、v0.81）。質点ごとの法線（格子隣接
// から推定）と相対風の法線成分で a = wind_drag*|u_n|*u_n*n
// の二次抗力を予測ステップに加える。接線（表皮）抗力は
// 無い。wind=0 かつ wind_drag>0 は静止空気への空気抵抗。
// gust は >=0 の突風振幅（m/s）、gust_freq は >=0 の周波数
// （Hz）。定常風に垂直な方向の決定的な正弦2倍音振動を
// ステップ時刻で加える（軌跡は t の純粋関数のまま）。
// 突風の方向は定常風から決まるため、wind=0 では効かない。
// friction=0 かつ bend=0 かつ thickness=0 かつ
// wind_drag=0 かつ self_friction=0 で v0.44 と数値一致。
// cloth_at_periodic はループアニメーション用（v1.18）：
// 突風を gust_freq でなく gust_cycles（周期あたりの整数
// 回数、基本波 gust_cycles/period＋第3倍音）で指定し、
// 外力を period ごとに正確に繰り返させる。状態は
// warmup_periods 周期ぶん過渡を積分した軌跡の位相
// mod(t, period) で読む（負の t も位相に畳まれる）ため、
// 散逸系では周期軌道に収束して巻き戻しの跳びが減衰する。
// seam ポートは残った不連続＝ループ周期の開始状態と
// 1周期後の状態の質点変位（位置・前位置）の最大値で、
// warmup が足りているかを assert で固定できる。
// gust=0 では定常風のみで任意の period が使えるが、
// 自励はためきが周期外力に引き込まれない領域では seam は
// 0に落ちず残差を測る。費用は初回が warmup＋位相ぶんの
// 積分、以降は checkpoint キャッシュでフレーム列の増分
// と端数だけ（巻き戻しごとに最大1周期の再積分）。
// period が0.25秒の倍数なら seam の両端状態が checkpoint
// に乗り追加ステップ0、dt=1/240 の倍数なら周期あたりの
// ステップ数が正確。steps は warmup 込みの積分ステップ数。
compound cloth_at(t: f32, cols: i32, rows: i32,
                  width: f32, height: f32, initial: vec3[],
                  pin_mode: i32,
                  sphere_c: vec3, sphere_r: f32, floor_y: f32,
                  friction: f32, bend: f32, thickness: f32,
                  wind: vec3, wind_drag: f32,
                  gust: f32, gust_freq: f32,
                  self_friction: f32,
                  color: vec3)
    -> (mesh: geometry, pos: vec3[], prev: vec3[],
        max_strain: f32, kinetic: f32,
        min_sphere_gap: f32, min_y: f32, min_self_dist: f32,
        steps: i32)
    // dt=1/240、重力9.81、減衰0.01/step、射影20回固定。
    // mesh は材質付き格子面。診断ポートで伸び・運動エネルギー・
    // 球への貫入・最低点・自己衝突の最小距離を assert できる。
    // min_self_dist は thickness までしか探さない上限付き
    // （== thickness は「それより近い対なし」、thickness=0
    // では 1e9）
compound cloth_at_tuned(t: f32, cols: i32, rows: i32,
                  width: f32, height: f32, initial: vec3[],
                  pin_mode: i32,
                  sphere_c: vec3, sphere_r: f32, floor_y: f32,
                  friction: f32, bend: f32, thickness: f32,
                  wind: vec3, wind_drag: f32,
                  gust: f32, gust_freq: f32,
                  self_friction: f32,
                  stiffness: f32, damping: f32,
                  color: vec3)
    -> (mesh: geometry, pos: vec3[], prev: vec3[],
        max_strain: f32, kinetic: f32,
        min_sphere_gap: f32, min_y: f32, min_self_dist: f32,
        steps: i32)
    // cloth_at のソルバつまみ公開版（v1.30）。stiffness は
    // 射影反復のスケール (0,1]（小さいほど柔らかく伸びる）、
    // damping はステップごとの速度除去率 [0,1)。cloth_at は
    // 1.0 / 0.01 固定。通常シーンは cloth_at、目標形状への
    // パラメータ探索（examples/search_cloth.scene）用にこちら。
    // 値は制作上のつまみで実測物性ではない（stiffness は
    // 固定20反復との相互作用込みの値）
compound cloth_at_periodic(t: f32, period: f32,
                  warmup_periods: i32,
                  cols: i32, rows: i32,
                  width: f32, height: f32, initial: vec3[],
                  pin_mode: i32,
                  sphere_c: vec3, sphere_r: f32, floor_y: f32,
                  friction: f32, bend: f32, thickness: f32,
                  wind: vec3, wind_drag: f32,
                  gust: f32, gust_cycles: i32,
                  self_friction: f32,
                  color: vec3)
    -> (mesh: geometry, pos: vec3[], prev: vec3[],
        max_strain: f32, kinetic: f32,
        min_sphere_gap: f32, min_y: f32, min_self_dist: f32,
        steps: i32, seam: f32)
    // 周期定常状態（v1.18、上記）。period>0、warmup_periods>=0、
    // gust_cycles>=0、gust>0 なら gust_cycles>=1 が require。
    // 実例 examples/cloth_loop.scene（2秒ループのカーテン、
    // warmup 3周期で seam 約0.9mm）
compound cloth_initial_xy(cols: i32, rows: i32,
                          width: f32, height: f32,
                          top_center: vec3, tilt: f32)
    -> (pos: vec3[])
    // XY平面に吊る初期格子（行0が上辺）。tilt で上辺回りに傾ける
compound cloth_initial_xz(cols: i32, rows: i32,
                          width: f32, depth: f32, center: vec3)
    -> (pos: vec3[])
    // XZ平面に置く初期格子（球に落とす用。行0が -Z 辺）
compound cloth_initial_folded(cols: i32, rows: i32,
                              width: f32, depth: f32,
                              center: vec3, gap: f32)
    -> (pos: vec3[])
    // 中央列で二つ折りにした初期格子（cols は奇数。右半分が
    // 左半分の上に gap だけ浮いて重なる。center は折り畳み
    // フットプリント中心・下層の高さ。自己衝突の実例用）
compound cloth_step(pos: vec3[], prev: vec3[],
                    cols: i32, rows: i32,
                    rest_x: f32, rest_y: f32,
                    dt: f32, gravity: f32, damping: f32,
                    iterations: i32, stiffness: f32, pin_mode: i32,
                    sphere_c: vec3, sphere_r: f32, floor_y: f32,
                    friction: f32, bend: f32, thickness: f32,
                    wind: vec3, wind_drag: f32,
                    self_friction: f32)
    -> (pos: vec3[], prev: vec3[])
    // 1ステップ（Verlet予測（風の圧力抗力含む）＋Jacobi射影
    // ＋摩擦・自己摩擦の速度編集）。thickness>0 で速い場合は
    // 自動サブステップ（上記、v0.92）。wind はそのステップの
    // 瞬時風速。ソルバ設定や風の履歴を変えたい場合は
    // こちらを直接 fold する

// lib/pendulum.scene — 振り子（閉形式）。揺れ面は X-Y、pivot は吊り点。
// angle = amplitude * cos(sqrt(9.81/length) * t + phase)
compound pendulum(t: f32, length: f32, amplitude: f32, phase: f32,
                  pivot: vec3)
    -> (parts: instances, bob: vec3, angle: f32)

// lib/ik.scene — 逆運動学（v0.14、先端姿勢の6DOFはv0.41）。ソルバは純粋コンパウンドで、
// 反復は fold の中。長さはすべて > 0 前提。部品は剛体の
// セグメント箱（メッシュ変形は geometry_skin、v0.31）
compound ik_two_bone(root: vec3, target: vec3,
                     len1: f32, len2: f32, pole: vec3)
    -> (elbow: vec3, tip: vec3, err: f32)
    // 解析的2ボーンIK（余弦定理）。肘は pole 側に曲がる。
    // 到達不能な目標は root->target 方向にクランプされ err > 0
compound ik_arm(root: vec3, target: vec3,
                len1: f32, len2: f32, pole: vec3, thickness: f32)
    -> (parts: instances, elbow: vec3, tip: vec3, err: f32)
    // ik_two_bone ＋ upper_arm/forearm/joint の部品集合（5部品）
compound ik_chain6(root: vec3, target: vec3, seg_len: f32,
                   max_bend: f32, iterations: f32,
                   init_dir: vec3, thickness: f32)
    -> (parts: instances, tip: vec3, err: f32, bend_max: f32)
    // 6セグメントチェーンのFABRIK（fold反復）。関節制限は
    // 隣り合うセグメント方向の偏差 <= max_bend（無制限は pi）。
    // 初期姿勢は root から init_dir 方向の直線で、固定反復回数・
    // 決定的。parts は chain 6個＋joint 7個。err は反復後の
    // 先端と目標の距離、bend_max は最終姿勢の最大の曲がり角。
    // チェーン長は6固定（関節位置はポートの束）。任意長は下記
compound ik_chain(root: vec3, target: vec3, lengths: f32[],
                  max_bend: f32, iterations: f32,
                  init_dir: vec3, thickness: f32)
    -> (parts: instances, tip: vec3, err: f32, bend_max: f32,
        joints: vec3[])
    // 任意長チェーン（v0.27）。セグメント長は f32[]（各 > 0）、
    // 関節位置は vec3[] の fold 状態で FABRIK を回す。関節制限・
    // 固定反復・決定的は ik_chain6 と同じ。parts は chain
    // セグメント箱＋joint 箱、joints は最終関節位置の配列
compound ik_arm6(root: vec3, target_frame: mat4,
                 len1: f32, len2: f32, hand_len: f32,
                 pole: vec3, thickness: f32)
    -> (parts: instances, elbow: vec3, wrist: vec3, tip: vec3,
        tip_frame: mat4, err: f32, ang_err: f32, wrist_bend: f32)
    // 6DOF IK・解析版（v0.41）。目標はフレーム（原点=先端位置、
    // +Z=手の向き、接続座標系の慣習）。手首点 = 目標原点 -
    // z*hand_len を ik_two_bone で狙い、手は目標フレーム通りに
    // 置く（球面手首）。向きは構成上厳密で、届かない場合も
    // ang_err は約0のまま err だけが残る。wrist_bend は前腕と
    // 手のなす角（制限はせず報告のみ）。parts は upper_arm /
    // forearm / hand / thumb（+Xにずれた非対称マーカーで
    // ねじれが見える）＋joint 箱
compound ik_chain_pose(root: vec3, target_frame: mat4,
                       lengths: f32[], max_bend: f32,
                       iterations: f32, init_dir: vec3,
                       thickness: f32)
    -> (parts: instances, tip: vec3, tip_frame: mat4,
        err: f32, ang_err: f32, bend_max: f32, joints: vec3[])
    // 6DOF IK・チェーン版（v0.41）。最後のセグメントが手で、
    // 手首点までの FABRIK（ik_chain）＋手セグメントを目標+Zに
    // 配置。関節制限は最終セグメントにも効き、目標+Zが前
    // セグメント方向から max_bend を超えて逸れる場合は
    // コーンクランプ＋手首点を解き直す（固定3パス）。不足分は
    // err と ang_err の両方に数値で出る。lengths は2個以上。
    // joints は先端関節を含み skin_chain_bones に渡せる
    // （先端のねじれは tip_frame が運ぶ）
compound ik_frame_angle_err(a: mat4, b: mat4) -> (angle: f32)
    // 2フレームの向きのなす回転角 [0, pi]。原点は無視

// lib/skinning.scene — IKチェーン＋スキニング統合（v0.32）。
// 関節位置列からボーン行列列を導出する。セグメントごとに
// フレーム（原点=始点関節、+Z=セグメント方向）を作り、
// ねじれは平行移動（前フレームを最短弧で回す）で決める。
// 関節位置だけでは軸周りの回転は決まらないため、ねじれ制御・
// ポールは無い（限界はファイル冒頭コメントに明記）
compound skin_chain_bones(bind: vec3[], current: vec3[], up: vec3)
    -> (bones: mat4[])
    // バインド／現在関節位置（同数、2個以上）からセグメント数分の
    // ボーン行列（バインドポーズからの相対変換）。current == bind
    // なら全て単位行列。geometry_skin にそのまま渡せる
compound tentacle(lengths: f32[], radius: f32, tip_ratio: f32,
                  sides: f32)
    -> (parts: geometry, bind_joints: vec3[], anchors: vec3[],
        total_len: f32)
    // 直立バインドポーズのテーパー付きチューブ（回転体、セグメント
    // あたり4リング）。anchors はセグメント中点で
    // geometry_skin_weights 用。実例 examples/tentacle.scene

// lib/mechanism.scene — クランク＋連接棒＋スライダ機構（v0.22）。
// 閉形式解（円と直線の交点）。axis がスライダ方向、normal は
// クランク平面の法線（axisと直交化される）。offset はスライダ軸の
// 横ずれ。全回転の条件は rod_len >= crank_r + |offset|。到達不能な
// 角度では err > 0 で不足量を報告（NaNにはならない）。部品は
// crank/*, rod/, piston/, guide/ の由来パス付き（8部品）
compound crank_slider(angle: f32, center: vec3,
                      axis: vec3, normal: vec3,
                      crank_r: f32, rod_len: f32, offset: f32,
                      thickness: f32)
    -> (parts: instances, pin: vec3, piston: vec3,
        piston_x: f32, err: f32)

// lib/room.scene — 部屋と家具（v0.17、干渉チェックの実例用）。
// bookshelf は原点が床中心・前面 +Z。room は床・壁・机・椅子2脚・
// 本棚を配置し、家具集合をポートごとに分けて返す（干渉assert用）。
// chair1_shift は1脚目を +Z へずらす量（負で机へ押し込む）。
// 由来パス（v0.20）: chairs/chair1, chairs/chair2, desk, shelf、
// 本は shelf/row/<段>/book。床・ラグ・壁は形状名のみ。
// 配置フレームと元パラメータ（v0.24）: 家具ごとの *_frame（mat4）と
// 構築パラメータを公開し、差し替え側がマジックナンバーなしで
// 作り直せる。フレーム／パラメータは元の配置の記録であり、
// 上書き後の現在値ではない（検証は最終 parts から取り直す）
compound bookshelf(w: f32, d: f32, h: f32, rows: f32)
    -> (parts: instances)
compound room(chair1_shift: f32)
    -> (parts: instances, floor: instances, walls: instances,
        desk_parts: instances, chair_parts: instances,
        shelf_parts: instances,
        desk_frame: mat4, chair1_frame: mat4, chair2_frame: mat4,
        shelf_frame: mat4,
        desk_w: f32, desk_d: f32, desk_h: f32,
        chair_seat_w: f32, chair_seat_d: f32, chair_seat_h: f32,
        chair_back_h: f32,
        shelf_w: f32, shelf_d: f32, shelf_h: f32,
        shelf_rows: f32)

// lib/wall.scene — 矩形開口付き壁（v0.36）。原点は壁面の床中心、
// 壁はX方向（x ∈ [-width/2, width/2]、y ∈ [0, height]）、室内側
// +Z、厚さは z=0 中心。ブーリアンが無いため開口周りのセグメント
// 分割（開口間の全高ストリップ＋開口上下）を内部で自動計算し、
// 寸法変更に追随する。枠（wall_frame、幅 min(0.07, 開口幅*0.25)、
// 奥行き thickness+0.04 で壁面から前後 0.02 ずつ出る）は開口
// 内側に付き、床レベルの開口（入口）には敷居が付かない。
// ガラス等を開口に嵌める場合は開口寸法から枠幅の2倍を引く。
// 枠部品は opening/<i> の由来パス付き。壁自体の命名は呼び出し側（"walls/back" 等）
compound wall(width: f32, height: f32, thickness: f32,
              openings: f32[])
    -> (parts: instances, opening_frames: mat4[],
        opening_sizes: vec3[], valid: bool)
    // openings は [cx, w, y0, h] の4つ組の平坦な列（cx は開口
    // 中心x、y0 は開口下端高さ）。cx 順にソート済みで x 方向に
    // 重ならないこと。opening_frames は開口ごとの接続口
    // （原点=開口下端中心、+Z=室内側、+Y=上）、opening_sizes は
    // 実際の（クランプ後の）w/h/厚さ。不正入力は決定的に処理
    // される：開口は壁範囲にクランプされ、退化セグメントは
    // 省略され、valid が false になる（クランプ発生・非正の
    // 寸法・配列長が4の倍数でない・未ソート・x方向の重なり）。
    // 重なる開口の和集合は保証しない（valid で検出して直すこと）
compound wall_one(width: f32, height: f32, thickness: f32,
                  open_cx: f32, open_w: f32, open_y0: f32,
                  open_h: f32)
    -> (parts: instances, opening_frame: mat4, opening_w: f32,
        opening_h: f32, valid: bool)
    // 単一開口（窓・入口）の便宜形。opening_w/h はクランプ後の
    // 実際の寸法。実例 examples/wall.scene
```

// lib/exp4_counter.scene — ベーカリーのショーケースカウンター
// （実験4・担当A）。原点は床中心、客側 +Z、店員側 -Z。
// counter_h は天板上面、display_h はその上のケース高さ。
// 由来パス case / cabinet / top、配置フレーム＋元パラメータ、
// customer_frame / staff_frame（立つ側フレーム）を公開
compound bakery_counter(w: f32, d: f32, counter_h: f32,
                        display_h: f32, shelf_levels: i32,
                        tray_cols: i32, door_count: i32)
    -> (parts: instances, case_parts: instances,
        cabinet_parts: instances, top_parts: instances,
        case_frame: mat4, cabinet_frame: mat4,
        customer_frame: mat4, staff_frame: mat4, ...)

// lib/exp4_table_set.scene — テーブル＋椅子セット（実験4・担当B）。
// 原点は卓中心下の床、長軸X、+Z長辺側が正面。table_h は天板上面。
// 由来パス table / chairs/chair/<k>、chair_frames: mat4[] と
// 全入力パラメータのエコー、footprint_min/max、valid を公開
compound cafe_table(table_w: f32, table_d: f32, table_h: f32)
    -> (parts: instances, top_y: f32)
compound table_set(table_w: f32, table_d: f32, table_h: f32,
                   side_chairs: i32, end_chairs: i32,
                   chair_seat_w: f32, chair_seat_d: f32,
                   chair_seat_h: f32, chair_back_h: f32,
                   chair_gap: f32, chair_color: vec3)
    -> (parts: instances, table_parts: instances,
        chair_parts: instances, table_frame: mat4,
        chair_frames: mat4[], chair_count: i32, top_y: f32,
        footprint_min: vec3, footprint_max: vec3, valid: bool, ...)

// lib/paint.scene — 形状・由来パスごとの塗り分けヘルパー
// （v0.51/v0.52、発光は v0.57）。without＋filter 定型を
// 形状名／パス引数で一般化。由来パス保持、塗った要素は末尾へ
// 移る。存在しない名前・パスは空振り
compound paint_shape(parts: instances, name: shape, color: vec3,
                     opacity: f32, roughness: f32)
    -> (parts: instances)
compound tint_shape(parts: instances, name: shape, color: vec3)
    -> (parts: instances)   // 色のみ（他は保持／既定）
compound paint_path(parts: instances, path: path, color: vec3,
                    opacity: f32, roughness: f32)
    -> (parts: instances)
compound tint_path(parts: instances, path: path, color: vec3)
    -> (parts: instances)   // 色のみ（同上）
compound glow_shape(parts: instances, name: shape, emissive: vec3)
    -> (parts: instances)   // 発光のみ（v0.57。他は保持／既定）
compound glow_path(parts: instances, path: path, emissive: vec3)
    -> (parts: instances)   // 発光のみ（同上）
compound paint_geometry_path(parts: geometry, path: path,
                             color: vec3, opacity: f32,
                             roughness: f32)
    -> (parts: geometry)    // geometry版（v0.85）。分割で頂点
                            // 複製、閉性は weld で戻す
compound glow_geometry_path(parts: geometry, path: path,
                            emissive: vec3)
    -> (parts: geometry)    // 発光のみ、geometry版（v0.85）

// lib/ground.scene — 地面パッチと接地の定型（v0.58）。
// 実験6（日本庭園）で地面上面高さの手合わせと、segment を
// 接地点に置くと地面下へ出ることが摩擦だった手当て。
// 地面は上面基準で指定し上面高さをポート公開する慣習の実体
compound ground_patch(name: shape, cx: f32, cz: f32,
                      w: f32, d: f32, thickness: f32, top_y: f32)
    -> (parts: instances, top_y: f32, frame: mat4)
    // スラブは上面 top_y から thickness だけ下へ。frame は
    // 上面中心（+Y 上、他軸は恒等）。require: w/d/thickness > 0
compound grounded(parts: instances, ground_y: f32)
    -> (parts: instances, lift: f32)
    // AABB 底面（instances_bounds_min(parts).y）が ground_y に
    // 一致するよう垂直移動。原点慣習によらず形状から測る。
    // 平らな上面に対して接触ちょうど（penetration 0）。
    // 机上面・棚板へ載せるのにも同じ形。空集合は require 違反
compound post(name: shape, base: vec3, top: vec3,
              w: f32, d: f32, embed: f32)
    -> (parts: instances, len: f32, lift: f32)
    // 地面に立つ棒。base は接地点、top は見える上端、embed は
    // 埋め込み深さ（0=上面に立つ、>0=杭のように埋める）。
    // 最低角が base.y - embed より下へ出ない。垂直なら lift 0
    // で上端正確、傾くと最低角一点で接し lift > 0（実際の
    // 上端は top + (0, lift, 0)）。底面は軸に垂直なまま
    // （水平切りはブーリアンが要るためしない）。
    // require: embed >= 0、w/d > 0、base != top 相当

// lib/fractal.scene — フラクタル図形の反復展開（v0.61）。
// 再帰は禁止のため fold で世代展開する定型の実体。
// ばらつきは決定的ハッシュで、乱数は使わない
compound fractal_tree(depth: i32, trunk_len: f32, trunk_thick: f32,
                      ratio: f32, angle: f32, twist: f32)
    -> (parts: instances, branches: f32, leaves: f32)
    // 枝分かれする木。原点から +Y へ成長。部品数
    // 2^(depth+1)-1（枝 2^depth-1＋葉 2^depth）。由来パスは
    // gen/<g>/branch と gen/<depth>/leaf で世代を区別。
    // require: 1 <= depth <= 20、0 < ratio < 1 等
compound sierpinski_tetra(depth: i32, size: f32)
    -> (parts: instances, cells: f32, cell: f32)
    // シェルピンスキー四面体。size^3 の立方体内に
    // 4^depth 個の箱（1辺 size / 2^depth）。色は位置の勾配。
    // require: 0 <= depth <= 12
compound menger_sponge(depth: i32, size: f32)
    -> (shape: field, cell: f32)
    // Menger スポンジを field の CSG 反復で。体積比
    // (20/27)^depth。抽出は field_to_geometry で。
    // require: 0 <= depth <= 3（式木が 3*(1+20+400+...) 本の
    // トンネル箱に育ち、抽出費用が跳ねるため）

// lib/procedural.scene — プロシージャルマテリアル（v0.62）。
// 色を位置の関数として生成時に評価する定型。ばらつきは
// hash01 / noise_f32（決定的、乱数なし）。要素の大きさが
// 模様の解像度になる
compound color_lerp(a: vec3, b: vec3, t: f32) -> (color: vec3)
compound quantize_factor(v: f32, levels: i32) -> (v: f32)
    // スカラー係数のパレット量子化（v1.01）。levels 段の
    // 等間隔ステップ（両端含む）へ丸める。0 = 恒等（連続）、
    // 1 = 中段0.5。require: levels >= 0
compound fbm_f32(p: vec3, seed: f32) -> (v: f32)
    // 4オクターブの値ノイズ和、[0, 1] に正規化
compound checker_factor(p: vec3, cell: f32) -> (v: f32)
    // XZ 平面の市松の偶奇（0 / 1）。require: cell > 0
compound wood_factor(p: vec3, freq: f32, seed: f32) -> (v: f32)
    // 木目：X 横断の年輪（freq は1mあたりの輪数）をノイズで
    // 歪ませた [0, 1]。木目は Z 方向に流れる
compound checker_floor(cols: i32, rows: i32, tile: f32,
                       thickness: f32, color_a: vec3,
                       color_b: vec3, roughness: f32,
                       seed: f32, mottle: f32, palette: i32)
    -> (parts: instances, tiles: f32)
    // 市松タイル床。原点中心、上面 y = 0。色は偶奇＋fbm むら
    // （mottle 0 で平坦な2色）。path は tiles/tile<n>。
    // palette はむら係数の量子化段数（0 = 連続、v1.01）。
    // 材質数は最大 2 * palette
compound plank_floor(planks: i32, strips: i32, segments: i32,
                     width: f32, length: f32, thickness: f32,
                     color_dark: vec3, color_light: vec3,
                     roughness: f32, seed: f32, palette: i32)
    -> (parts: instances, pieces: f32)
    // 木の板張り床。板は幅方向 strips × 長さ方向 segments に
    // 分割して木目を標本化。板ごとのハッシュ色むら付き。
    // 原点中心、上面 y = 0。path は planks/plank<n>。
    // palette は木目・色むら係数の量子化段数（0 = 連続、
    // v1.01）。材質数は最大 palette * palette
compound panel_wall(cols: i32, rows: i32, width: f32,
                    height: f32, thickness: f32,
                    color_bottom: vec3, color_top: vec3,
                    roughness: f32, seed: f32, mottle: f32,
                    palette: i32)
    -> (parts: instances, panels: f32)
    // グラデーション＋むらのパネル壁。XY 平面、底辺 y = 0、
    // x 中心、前面 +Z。path は panels/panel<n>。
    // palette はグラデーション・むら係数の量子化段数
    // （0 = 連続、v1.01）。材質数は最大 palette * palette

// lib/gear.scene — 歯車・ピニオン・ガンギ車（v0.68）。
// XY 平面・軸 +Z・歯0は +X 中心。台形歯（押し出しプロファイル
// の collect）＋リム環＋スポーク＋ハブのマージで、ブーリアン
// 無しでもスポーク付き車輪が作れる。spokes = 0 でソリッドな
// ピニオン。歯形は台形近似（共役ではない）だが噛み合い位相は
// 正確：N_d (theta_d - phi) + N_v (theta_v - phi - pi) = pi
compound gear_pitch_radius(teeth: i32, module_size: f32)
    -> (r: f32)
    // ピッチ半径 = module * teeth / 2。require: teeth >= 4 等
compound gear_mesh_angle(driver_angle: f32, driver_teeth: i32,
                         driven_teeth: i32, center_dir: f32)
    -> (angle: f32)
    // 外歯車噛み合いの従動角。center_dir は駆動→従動の中心方向
compound gear(teeth: i32, module_size: f32, thickness: f32,
              hub_r: f32, spokes: i32, spoke_w: f32, lean: f32)
    -> (parts: geometry, pitch_r: f32, tip_r: f32, root_r: f32)
    // 歯先 +0.9 module、歯底 -1.1 module、ピッチ円上の歯厚は
    // 円ピッチの半分。lean は歯先の接線方向ずれ（円ピッチ比）
compound escape_wheel(teeth: i32, tip_r: f32, root_r: f32,
                      thickness: f32, lean: f32)
    -> (parts: geometry)
    // クラブ歯ガンギ車。lean 正で歯先が +角度（反時計回り）へ傾く

// lib/watch.scene — 機械式時計ムーブメント（v0.68）。
// テンプ 2 Hz が運動を規定し、ガンギ車は1拍に半ピッチ進んで
// 拍間はロック、輪列の全角度はステップしたガンギ角から
// 噛み合い関係を逆向きに辿って導出する（秒針も小ステップで
// 刻む）。香箱 8h → 二番車 1h → 三番車 8min → 四番車 1min →
// ガンギ車 7.5s、モーション作業は 12:1。実例 examples/watch.scene
compound watch_tau(t: f32)
    -> (tau: f32, beat: f32, beat_frac: f32, impulse: f32)
    // ステップした輪列時間 tau（実時間から最大半拍遅れる）
compound watch_balance_angle(t: f32) -> (angle: f32)
compound watch_escape_angle(t: f32) -> (angle: f32)
compound watch_angles(tau_t: f32)
    -> (barrel: f32, center: f32, third: f32, fourth: f32,
        escape: f32, minute: f32, hour: f32, second: f32,
        minute_wheel: f32, hour_wheel: f32)
    // ステップ時間 tau における全車輪・針の角度（表示開始
    // 10:09:35）。周期・比の assert は tau の差分で書く
compound watch_movement(t: f32)
    -> (gears: geometry, parts: instances, tau_t: f32,
        balance: f32, escape: f32, minute: f32, hour: f32,
        second: f32)
    // スケルトンムーブメント全体。gears は材質付きマージ済み
    // geometry、parts は目盛り・ルビー・ネジ等の instances

// lib/parts.scene — geometry 家具部品（v0.69）。箱部品
// （chair/desk 等）のメッシュ側の対で、旋盤脚・ノブ・
// 取っ手・モールディング・クッション・曲線レール。
// 原点・前面 +Z は各部品に明記し、top_y と top_frame
// （上面中心の接続フレーム）を公開する。材質は付かない
// （呼び出し側が geometry_material で塗る）。
// segments は分割数の著者予算（回転体・掃引は24〜32が目安）
compound detail_segments(base: f32, detail: f32) -> (n: f32)
    // 分割数を detail 倍にスケール（v0.78）。
    // max(min(base, 2), round(base * detail))、detail 1.0 で恒等
compound turned_leg(height: f32, radius: f32, segments: f32)
    -> (parts: geometry, top_y: f32, top_frame: mat4)
    // 旋盤脚（台座・くびれ・球部・テーパー軸・襟）。
    // 底 y=0、上 y=height、radius は球部の最大半径。閉じた立体
compound bun_foot(radius: f32, height: f32, segments: f32)
    -> (parts: geometry, top_y: f32, top_frame: mat4)
    // 饅頭脚。底 y=0（平らな裏面）、上 y=height に
    // 半径 0.68*radius の平らな受け面
compound knob(radius: f32, height: f32, segments: f32)
    -> (parts: geometry, top_y: f32, top_frame: mat4)
    // 軸・首・球グリップのノブ。取り付け面 y=0、軸 Y。
    // 引き出し前面へは mat4_rotation_x(pi/2) で向ける
compound pull_handle(span: f32, rise: f32, tube_r: f32,
                     segments: f32)
    -> (parts: geometry, top_y: f32, top_frame: mat4,
        mount_span: f32)
    // 引き出し取っ手。取り付け面 z=0、留め金具は
    // x=+-span/2、グリップ中心 z=rise で X 方向
compound molding_bar(length: f32, height: f32, depth: f32)
    -> (parts: geometry, top_y: f32, top_frame: mat4)
    // モールディング材（玉縁・くびれ・玉縁の断面を
    // X 方向に押し出し）。長さ中心が原点、背面 z=0、
    // 前面 z=depth、上下は y=+-height/2
compound cushion(size: vec3, radius: f32, segments: f32)
    -> (parts: geometry, top_y: f32, top_frame: mat4)
    // クッション（丸み付き箱）。底面中心が原点、
    // 上面 y=size.y。radius が size.y/2 に近いほど枕形
compound curved_rail(length: f32, rise: f32, tube_r: f32,
                     segments: f32)
    -> (parts: geometry, top_y: f32, top_frame: mat4)
    // XY 平面の弧レール。両端 x=+-length/2・y=0、
    // 頂部 y=rise（椅子の笠木等）
compound cylinder_between(a: vec3, b: vec3, radius: f32,
                          segments: f32)
    -> (parts: geometry, len: f32, frame: mat4)
    // 2点間円柱（v1.17）：キャップ中心が a と b に一致する
    // 円柱で、箱セグメント（lib/segment）の geometry 版。
    // 四肢・ロッド・計算した関節同士を結ぶ支柱に。frame は
    // segment_frame（中点原点、+Z が a->b）で、関節球・袖・
    // 殻を同じ基底に置ける。len は |b-a|。閉じた立体、
    // 材質なし。require: radius > 0、a != b
// 上記8部品には塗装済み変種 *_painted(..., color: vec3,
// roughness: f32) がある（v0.77）。同じポートを返し、
// 不透明度1の明示材質付き。単品配置の
// geometry_material(..., 1.0, roughness) の定型を省く。
// 複数部品を同材質でまとめて塗る場合は従来通り
// geometry_material で一括する方が材質表も読みも良い

// lib/furniture.scene — 造形家具一式（v0.70）。parts の
// 部品で組んだ家具で、材質は色パラメータ（木／布／真鍮）、
// 粗さは役割ごとに固定、分割数は部品内に固定（1点数千面）。
// 原点は床中心、前面 +Z、top_y / top_frame 公開。
// 全家具は末尾に detail: f32（0.25〜2、v0.78）を取り、
// テッセレーション分割数を detail_segments で一括スケール
// する。detail 1.0 が従来の部屋スケール予算そのもの、
// 0.5 で反復レンダ用に面数を約1/3減らせる（構造的な個数
// ＝本スロット・ボタン・プロファイル点数はスケールしない）
compound armchair(wood: vec3, fabric: vec3, brass: vec3,
                  detail: f32)
    -> (parts: geometry, top_y: f32, top_frame: mat4)
    // 旋盤脚＋クッション＋曲線笠木＋真鍮フィニアル。高さ1.05
compound loveseat(wood: vec3, fabric: vec3, brass: vec3,
                  detail: f32)
    -> (parts: geometry, top_y: f32, top_frame: mat4)
    // ロールアーム＋座面/背クッション2枚＋饅頭脚。幅約1.59
compound round_table(radius: f32, height: f32,
                     wood: vec3, brass: vec3, detail: f32)
    -> (parts: geometry, top_y: f32, top_frame: mat4)
    // 丸天板（回転体）＋旋盤ペデスタル＋円盤台＋饅頭脚
compound cabinet(width: f32, depth: f32, height: f32,
                 wood: vec3, brass: vec3, detail: f32)
    -> (parts: geometry, top_y: f32, top_frame: mat4)
    // 饅頭脚＋引き出し2杯（取っ手）＋框扉2枚（ノブ）＋
    // コーニス/台輪モールディング
compound bookshelf_mesh(width: f32, depth: f32, height: f32,
                        rows: i32, slots: i32, wood: vec3,
                        seed: f32, detail: f32)
    -> (parts: geometry, top_y: f32, top_frame: mat4)
    // 丸み棚板＋本の列（決定的パレット、傾いた本、花瓶）。
    // slots は1段の本スロット数（v0.77。内寸/slots が
    // 0.10〜0.20 程度になるよう選ぶ。1.5m 幅で約10）。
    // seed で本の寸法・色が変わる（面数は不変）。
    // 面グループ由来パス frame / books / vase 付き
compound floor_lamp(height: f32, brass: vec3, shade: vec3,
                    glow: vec3, detail: f32)
    -> (parts: geometry, top_y: f32, top_frame: mat4)
    // 回転体ベース＋真鍮ステム＋発光シェード（閉じた回転体）
compound writing_desk(width: f32, depth: f32, height: f32,
                      wood: vec3, brass: vec3, detail: f32)
    -> (parts: geometry, top_y: f32, top_frame: mat4,
        seat_frame: mat4, width: f32, depth: f32,
        height: f32)
    // 書き物机（v0.77）：丸み天板＋モールディング幕板＋
    // 旋盤脚＋引き出し3杯の台座（取っ手）＋浅い引き出し。
    // seat_frame は椅子の置き場所（床・前面・机向き）。
    // 面グループ由来パス top / legs / aprons / pedestal /
    // drawers / handles 付き
compound desk_chair(seat_h: f32, wood: vec3, leather: vec3,
                    brass: vec3, detail: f32)
    -> (parts: geometry, top_y: f32, top_frame: mat4,
        seat_y: f32, seat_frame: mat4)
    // デスクチェア（v0.77）：旋盤脚＋革クッション＋曲線
    // 笠木＋真鍮フィニアル。前面 +Z（座る人が向く向き）。
    // 面グループ由来パス frame / seat / back / finials 付き
compound desk_lamp(height: f32, brass: vec3, shade: vec3,
                   glow: vec3, detail: f32)
    -> (parts: geometry, top_y: f32, top_frame: mat4,
        head_frame: mat4)
    // デスクランプ（v0.77）：回転体ベース＋弧アーム
    // （+X へ届く）＋発光シェード＋電球。底面 y=0 で
    // 机上に置く。面グループ由来パス base / arm / shade /
    // bulb 付き

// lib/timing.scene — 区間タイミングの共有（v1.17）。
// 境界時刻列（非減少の f32[]、キーフレームと同じ約束：
// 区間 i は [times[i], times[i+1]]、重複境界は長さ0の区間
// ＝ステップで後の区間が勝ち、範囲外の t は端の区間に
// クランプ）を1つの値として持ち、全チャネルを区間番号への
// 関数として書く。境界列は小さなコンパウンドで返して
// 複数コンパウンドで共有するのが定型（実例
// examples/timing.scene、experiments/exp_m_karakuri.scene）。
// 値の補間はキーフレーム組み込みの担当で、同じ境界列を
// そのまま渡せる。こちらは区間番号で答える問い合わせ側。
// 減少する境界列と範囲外の区間番号は require 違反
// （呼び出し側の誤り。黙って近い値で代用しない）
compound segment_at(times: f32[], t: f32)
    -> (index: f32, u: f32, local: f32, duration: f32)
    // t がどの区間か（index、端にクランプ）、区間内の
    // 正規化進行 u（[0,1] クランプ）、区間開始からの秒数
    // local（[0, duration] クランプ）、区間の長さ duration
compound segment_duration(times: f32[], index: f32)
    -> (duration: f32)
    // 区間 index の長さ。ランプ長を区間から導出する用
    // （例：中点で峰になるお辞儀は ramp = duration / 2）
compound segment_u(times: f32[], index: f32, t: f32) -> (u: f32)
    // 区間 index 内の正規化進行（[0,1] クランプ）。長さ0の
    // 区間はその時刻で 0→1 にステップ
compound segment_u_smooth(times: f32[], index: f32, t: f32)
    -> (u: f32)
    // segment_u の smoothstep 版（区間両端で速度0）
compound segment_pulse(times: f32[], index: f32, t: f32,
                       ramp_in: f32, ramp_out: f32) -> (v: f32)
    // 区間 index に対する台形の活動量：区間前 0、最初の
    // ramp_in 秒で線形に 1 へ、保持、最後の ramp_out 秒で
    // 0 へ戻り、区間終了時点で 0。歩行量・転回量の形。
    // ramp 0 はステップ。ランプが区間より長いと重なって
    // 峰は 1 未満（2つのランプ係数の min）
compound segment_pulse_smooth(times: f32[], index: f32,
                              t: f32, ramp_in: f32,
                              ramp_out: f32) -> (v: f32)
    // segment_pulse の smoothstep ランプ版。
    // ramp_in = ramp_out = duration / 2 で区間中点に峰を
    // 持つ滑らかな山になり、(開始,0)・(中点,1)・(終了,0)
    // の _smooth キーフレームと一致する

// lib/joint.scene — 関節階層の定型（v1.19）。親子変換の
// 合成に名前を付ける lib 定型で、言語機能ではない。
// 親は mat4 の値として明示的に渡し、階層は値のデータ
// フローそのもの（登録簿・名前による親参照・隠れた
// シーングラフは無い）。2つの形は部品をどの座標で
// 作るかで分かれる：joint_child は関節局所座標
// （原点＝関節）、joint_pivot は親座標の静止姿勢を
// 支点の周りに回す。取り付けは m * parts、アンカー点は
// m * p。実例 examples/joint_chain.scene（3リンク
// アーム）と experiments/exp_m_karakuri.scene（胴の
// お辞儀＝joint_pivot、頭＝joint_pivot_quat、お盆と
// 湯呑み・歯車・屏風＝joint_child）
compound joint_child(parent: mat4, offset: vec3, rot: mat4)
    -> (m: mat4)
    // parent * T(offset) * rot。関節は親空間で offset の
    // 位置にあり、そこで rot 回転する
compound joint_child_quat(parent: mat4, offset: vec3,
                          q: quat) -> (m: mat4)
    // joint_child の quat 版
compound joint_pivot(parent: mat4, pivot: vec3, rot: mat4)
    -> (m: mat4)
    // parent * T(pivot) * rot * T(-pivot)。静止姿勢を
    // 親座標で作り、pivot（親座標）の周りに回す。
    // rot が単位なら m = parent
compound joint_pivot_quat(parent: mat4, pivot: vec3,
                          q: quat) -> (m: mat4)
    // joint_pivot の quat 版（頭のお辞儀等）
compound joint_chain(root: mat4, offsets: vec3[],
                     rots: mat4[])
    -> (frames: mat4[], tip: mat4)
    // FK チェーン：frames[i] = joint_child(frames[i-1]
    // または root, offsets[i], rots[i])、tip は最後の
    // フレーム（空チェーンでは root）。長さ不一致は
    // require 違反で、評価は共通の接頭辞で続く
compound joint_chain_quat(root: mat4, offsets: vec3[],
                          quats: quat[])
    -> (frames: mat4[], tip: mat4)
    // joint_chain の quat 版（keyframe_quat の出力を
    // そのまま渡せる）

// lib/raycast.scene — レイキャスト配置の定型（v1.24）。
// 実験13の花壇で花が固定高さ配置のため葉の山の上で浮いた
// ことへの手当て。支持は instances と geometry の混在で
// 受け（どちらか空でもよい）、近い方の表面が勝つ
// （タイは instances 側）。配置は真下レイで測り、ミスでは
// 部品を変えず hit=false を返す（浮いたまま黙って置かず、
// assert で捕まえる）。sink は表面への埋め込み深さ
// （0=接触ちょうど、>0=葉に nestle する等）。from_y は
// 表面より上でなければならない。実例
// examples/raycast_placement.scene（花壇＋岩のピン）と
// 実験13の花壇（seated ポート＋隙間 assert）
compound raycast_scene(support_i: instances,
                       support_g: geometry,
                       origin: vec3, dir: vec3)
    -> (hit: bool, distance: f32, point: vec3,
        normal: vec3, path: path)
    // 混在支持へのレイキャスト。ミスは hit=false、
    // distance +inf、point は origin、normal 零、path ""
compound grounded_on(parts: instances, support_i: instances,
                     support_g: geometry, x: f32, z: f32,
                     from_y: f32, sink: f32)
    -> (parts: instances, hit: bool, point: vec3,
        normal: vec3, path: path)
    // grounded の表面版：(x, from_y, z) から真下へ撃ち、
    // AABB 底面がヒット表面の sink 下に来るよう垂直移動。
    // x/z はレイの探針位置（通常は部品中心）。空集合・
    // sink < 0 は require 違反
compound grounded_on_mesh(mesh: geometry,
                          support_i: instances,
                          support_g: geometry, x: f32, z: f32,
                          from_y: f32, sink: f32)
    -> (mesh: geometry, hit: bool, point: vec3,
        normal: vec3, path: path)
    // grounded_on の geometry 版
compound aligned_on(parts: instances, support_i: instances,
                    support_g: geometry, x: f32, z: f32,
                    from_y: f32, sink: f32)
    -> (parts: instances, hit: bool, point: vec3,
        normal: vec3, path: path)
    // 法線合わせ配置：部品は底中心原点・局所 +Y 上で作り、
    // +Y を表面法線へ回してヒット点（sink だけ法線方向へ
    // 沈める）に置く。接線方向は法線から決定的に決まる
    // （法線 +Y で恒等回転）。特定の向きが要るなら部品側に
    // ヨーを焼く
compound aligned_on_mesh(mesh: geometry,
                         support_i: instances,
                         support_g: geometry, x: f32, z: f32,
                         from_y: f32, sink: f32)
    -> (mesh: geometry, hit: bool, point: vec3,
        normal: vec3, path: path)
    // aligned_on の geometry 版

// lib/camera.scene — カメラ投影の測定（v1.29）。
// view.camera note は提示意図の宣言だが、その値で対象が
// 画面のどこに・どの大きさで写るかは従来シーン側で測れ
// なかった。ここは render.py と同じ規約（方位/仰角/画角は
// 度、方位0は注視点の +Z 側、正で +X 側へ、画角は垂直、
// aspect は幅/高さ）で投影を通常の数値として返す lib 定型
// で、言語機能でも組み込みでもない。画面座標は NDC 様
// （x 右・y 上・画面端 ±1）、width/height はその単位の
// 全幅（2.0 で画面いっぱい）、margin は 1-max(|x|,|y|)
// （負は画面外）。カメラパラメータを scene 引数にして
// 中心・大きさ・margin を名前付き output で公開すれば、
// tools/search.py で構図そのものを探索でき、結果を
// 既定値と view.camera note に焼き込める（実例：街角
// シーンと experiments/exp_n_street_corner_camera.json）。
// 遮蔽は測らない（中心・大きさ・画面内でも手前の部品に
// 隠れうる。必要ならレイキャストで別途言う）
compound camera_eye(azimuth: f32, elevation: f32,
                    distance: f32, target: vec3)
    -> (eye: vec3)
    // view.camera 規約の視点位置。distance <= 0 は require
compound camera_project_point(azimuth: f32, elevation: f32,
                              distance: f32, target: vec3,
                              fov: f32, aspect: f32,
                              point: vec3)
    -> (x: f32, y: f32, depth: f32)
    // 1点の投影。depth は前方軸距離（m、正がカメラ前方）。
    // 視点面以後の点は分母クランプで x/y が有限に飽和し、
    // depth が真実を返す（棄却は depth への制約で行う）
compound camera_project_bounds(azimuth: f32, elevation: f32,
                               distance: f32, target: vec3,
                               fov: f32, aspect: f32,
                               bounds_min: vec3,
                               bounds_max: vec3)
    -> (center_x: f32, center_y: f32, width: f32,
        height: f32, margin: f32, min_depth: f32)
    // AABB 8頂点の投影範囲（対象グループの
    // instances_bounds_min/max 等を渡す）。シルエットでなく
    // 箱の画面フットプリントなので margin は保守的

// lib/outdoor.scene — 屋外制作の定型（v1.33）。
// 実験13（街角）の作者が自作した約450行を抽出したもの。
// 区間記述の箱：街区配置は「x 6..13, z -12.5..-6」という
// 区間が自然で、中心＋寸法の手計算が配置ミスの温床だった。
// 区間の順序は require で守る（逆順は鏡像でなくエラー）
compound box_interval(name: shape, x0: f32, x1: f32,
                      y0: f32, y1: f32, z0: f32, z1: f32,
                      color: vec3, rough: f32)
    -> (parts: instances)
compound box_interval_opacity(name: shape, x0: f32, x1: f32,
                              y0: f32, y1: f32, z0: f32, z1: f32,
                              color: vec3, opacity: f32,
                              rough: f32) -> (parts: instances)
compound box_interval_emissive(name: shape, x0: f32, x1: f32,
                               y0: f32, y1: f32, z0: f32, z1: f32,
                               color: vec3, emissive: vec3)
    -> (parts: instances)
compound box_center(name: shape, c: vec3, s: vec3,
                    color: vec3, rough: f32) -> (parts: instances)
    // 中心＋寸法で述べる部品用（縁石・板材等）
compound ellipsoid_painted(c: vec3, r: vec3, color: vec3,
                           rough: f32) -> (parts: geometry)
compound cylinder_y_painted(c: vec3, radius: f32, h: f32,
                            color: vec3, rough: f32)
    -> (parts: geometry)
compound rounded_box_painted(c: vec3, s: vec3, radius: f32,
                             color: vec3, rough: f32)
    -> (parts: geometry)
// 街路の家具・植栽。原点は底面中心・底 y=0（特記除く）、
// 全要素明示材質。混在部品は (parts, mesh) の対で返り、
// 配置側で両方に translate＋prefix を書く（混在を束ねる
// 型は無い。DESIGN v1.33 の判断）。色は実験13の固定
// パレットで、塗り替えは形状名が取っ手
compound street_tree(seed: f32) -> (parts: instances, mesh: geometry)
compound hedge(w: f32, d: f32) -> (parts: instances, mesh: geometry)
compound flower_bed(w: f32, d: f32, seed: f32)
    -> (parts: instances, mesh: geometry, seated: bool)
    // 花はレイキャストで表面に着座（v1.24）。seated を
    // assert すれば浮きが捕まる
compound street_lamp(dx: f32, dz: f32) -> (mesh: geometry)
    // 発光バルブ付き。腕は (dx, dz) 方向へ伸びる
compound bench() -> (parts: instances)          // -Z 向き
compound vending_machine() -> (parts: instances) // 正面 +Z、発光表示
compound bicycle() -> (mesh: geometry)  // X 沿い、車輪接地 y=0
compound stop_sign() -> (mesh: geometry)       // +Z 向き
compound hydrant() -> (mesh: geometry)
compound trash_bin() -> (mesh: geometry)
compound manhole(cx: f32, cz: f32, top_y: f32) -> (mesh: geometry)

// lib/bezier.scene — Bezier断面曲線（v1.38）。
// 少数の制御点で書ける曲線は LLM 向きで、パラメータ数が
// 少ない分シルエット/表面探索の対象にもなる、という
// ChatGPT提案（参考画像モデリング）への小さい第一歩。
// 新しい型は作らず、曲線は制御点（vec3 / vec3[]）そのもの
// で、ここは既存の生成操作（lathe/extrude/sweep）が取る
// 点列へ標本化する lib 定型。分割数は他の segment 数と
// 同じく著者の予算として呼び出し側に見える。t は
// クランプしない（範囲外は多項式の外挿）。接線は微分
// dP/dt で正規化しない（向きが要れば呼び出し側で
// normalize）。実例：examples/bezier_sections.scene
// （回転体・押し出し輪郭・掃引アーチ）と
// examples/search_bezier.scene（制御点6つまみの
// シルエット探索）
compound bezier2(p0: vec3, p1: vec3, p2: vec3, t: f32)
    -> (p: vec3)
compound bezier3(p0: vec3, p1: vec3, p2: vec3, p3: vec3,
                 t: f32) -> (p: vec3)
compound bezier2_tangent(p0: vec3, p1: vec3, p2: vec3,
                         t: f32) -> (d: vec3)
compound bezier3_tangent(p0: vec3, p1: vec3, p2: vec3,
                         p3: vec3, t: f32) -> (d: vec3)
compound bezier2_points(p0: vec3, p1: vec3, p2: vec3,
                        n: f32) -> (points: vec3[])
    // n 区間・n+1 点（両端含む）。require: n >= 1
compound bezier3_points(p0: vec3, p1: vec3, p2: vec3,
                        p3: vec3, n: f32) -> (points: vec3[])
// 制御点列の区分3次チェーン。制御点数は 3k+1
// （アンカー, 制御, 制御, アンカー, ...）で、
// require が形を守る。継ぎ目の連続性（G1 は隣接制御点の
// 共線）は著者の選択で、強制しない（唇・足のような
// 意図的な角が正当な断面形状のため）
compound bezier_chain_points(ctrl: vec3[], per: f32)
    -> (points: vec3[])
    // 1区間あたり per 分割、k*per+1 点、継ぎ目は1回だけ
compound bezier_chain_loop_points(ctrl: vec3[], per: f32)
    -> (points: vec3[])
    // 閉ループ用（押し出し輪郭）。最後のアンカーは最初と
    // 一致が require で、重複する終点は落として k*per 点
// 断面形の生成操作。制御点の約束は各操作のプロファイル
// 規約通り（lathe は x=半径・y=高さ、extrude は x/z 平面、
// sweep は3Dパス）
compound bezier_chain_lathe(ctrl: vec3[], per: f32,
                            segments: f32) -> (parts: geometry)
compound bezier_chain_extrude(ctrl: vec3[], per: f32,
                              height: f32) -> (parts: geometry)
compound bezier_chain_sweep(ctrl: vec3[], per: f32,
                            radius: f32, sides: f32)
    -> (parts: geometry)

## 最小の実例

```text
import "../lib/chair.scene";

scene {
  let standard = chair(seat_w: 0.45, seat_d: 0.45, seat_h: 0.45, back_h: 0.45);
  let counter  = chair(seat_w: 0.42, seat_d: 0.42, seat_h: 0.65, back_h: 0.30);
  instance standard.parts;
  instance mat4_translation(vec3(1.1, 0.0, 0.0)) * counter.parts;
  output instances_count(standard.parts);
  assert "chair part count" instances_count(standard.parts) == 13.0;
  assert "four legs" instances_count_shape(standard.parts, "leg") == 4.0;
}
```

新しい部品コンパウンドの定型：

```text
compound bench(width: f32, seat_h: f32) -> (parts: instances) {
  let t = 0.04;
  let seat = instances_one("bench_seat",
    mat4_translation(vec3(0.0, seat_h, 0.0))
      * mat4_scale(vec3(width, t, 0.4)));
  let legs = collect i in range(2.0) {
    let sx = if i == 0.0 { -1.0 } else { 1.0 };
    instances_one("bench_leg",
      mat4_translation(vec3(sx * (width * 0.5 - 0.05), seat_h * 0.5, 0.0))
        * mat4_scale(vec3(0.05, seat_h, 0.35)))
  };
  return seat + legs;
}
```

## 実行・プレビュー

作業ディレクトリはプロジェクトルート（`dcc.py` のある場所）。

```sh
# ビルドして実行（数値出力が stdout、ビルド情報は stderr）
python3 dcc.py run examples/chair.scene

# 要約表示：instance行の全量ではなく、総数・形状名ごとの個数・
# 全体バウンディングボックスだけを末尾に追加（フレーム列では各フレーム）
python3 dcc.py run examples/desk_room.scene --summary

# 干渉チェック（v0.17、geometry対象化 v0.96）：出力された
# 全インスタンスと全ジオメトリ（パスグループ内の連結成分ごと
# のAABB）をグループごとに走査し、要素ペアAABBが eps より深く
# 侵入するグループ対を末尾に報告する。意図的な接合（脚が座面に
# 入る等）も候補に出るので、接して当然の形状名は
# --overlap-ignore で除外し（geometry は末尾セグメント・
# グループキー・完全パスでも一致）、接合の侵入量以下は
# --overlap-eps で切る。言語側の instances_penetration /
# geometry_penetration と同じ符号規約で、こちらは著者が集合を
# 選ばず全体を走査する診断用。splats は対象外（出ていれば
# ヘッダに splats-unchecked と出る）。終了コードはシーンの
# assert結果のまま（干渉の有無では変わらない）だが、比較する
# 要素ペアが1つも無い場合は result no-targets と報告して
# 終了コード2になる（何も調べていないチェックを通さない）
python3 dcc.py run examples/room.scene --check-overlap \
  --overlap-ignore floor,wall,rug --overlap-eps 0.03
python3 dcc.py run examples/room_clash.scene --check-overlap \
  --overlap-ignore floor,wall,rug --overlap-eps 0.03

# 干渉チェックのパス粒度（v0.36）：--overlap-by-path <深さ> で
# グループ化を由来パス接頭辞（先頭<深さ>セグメント）に切り替える
# （--check-overlap を含意）。両側が同じグループの報告は部品内部の
# 接合（internal）、違うグループ同士は別部品間の衝突（cross）で、
# 結果行に内訳が出る。パスが深さより短い部品はパス全体、パス無し
# 部品は形状名でグループ化。--overlap-ignore は形状名に加えて
# グループキー全体にも一致する。深さは正の整数（部品の個体が
# 何セグメント目で分かれるかに合わせる：cafe/chairs/chair1 なら3）
python3 dcc.py run experiments/exp_d_cafe.scene \
  --overlap-by-path 3 --overlap-ignore floor,wall
# -> overlap-check result 10 overlapping group pair(s) (internal 10, cross 0)
python3 dcc.py run examples/room_clash.scene \
  --overlap-by-path 2 --overlap-ignore floor,wall,rug
# -> overlap desk chairs/chair1 pairs 5 ... (internal 4, cross 1)

# geometry のみ出力するシーン（プロトタイプ束縛でベイクした
# 子供部屋、実験9）もそのまま走査できる（v0.96）
python3 dcc.py run experiments/exp_j_kids_room.scene \
  --overlap-by-path 2 --overlap-ignore floor,wall,glass,rug
# -> overlap-check groups 8 elements 138 ... (internal 7, cross 0)

# 時間入力のあるシーン
python3 dcc.py run examples/pendulum.scene --time 1.0
python3 dcc.py run examples/pendulum.scene --frames 96 --dt 0.0416667

# シーン引数（v0.64）：メタデータ表示と値の上書き
python3 dcc.py run examples/scene_params.scene --list-params
python3 dcc.py run examples/scene_params.scene \
  --param seat_w=0.7 --param steps=16 --param with_back=false \
  --param tint=0.2,0.4,0.9

# 数値のみ評価（v1.25）：形状の出力行（instance / material /
# splat / geometry / instanced ブロック）を止め、output /
# assert / require / note / summary 行だけを出す。多数の候補を
# 評価するホスト（下記の数値探索）が、捨てる形状の印字に
# 払わないため。--summary の個数は記録が残るので不変
python3 dcc.py run examples/search_room.scene --values-only
#
# バッチ評価（v1.34）：--batch は1プロセスで多数の評価を
# 受ける。stdin に1行1評価で name=value の列（空行は起動時の
# 値＝既定値＋コマンドライン --param で評価。起動時の値は
# 評価ごとに復元されるので候補同士は漏れない）、quit で終了。
# 応答は通常の出力行の後に batch-end <rc> 行（rc は通常実行の
# 終了コードと同じ：0、assert/require 失敗で1、パラメータ
# 拒否で2。その評価は行われない）。評価中のランタイムエラーは
# プロセスごと終了するので、ホストは batch-end の無い EOF を
# 見て再起動する（数値探索はそうして候補を切り分ける）。
# dcc_eval の再評価をサブプロセスのホストにも開いた形で、
# 候補ごとのプロセス起動費用を払わないため
printf 'chair_x=0 chair_z=0 chair_yaw=0\n\nquit\n' | \
  python3 dcc.py run examples/search_room.scene \
  --values-only --batch

# 数値探索（v1.25、制作時探索）：探索対象パラメータと範囲・
# 制約（名前付き output への不等式）・評価関数（名前付き
# output の重み付き和）を JSON で宣言し、決定的グリッド＋
# パターン探索の局所精密化で解を求める。コンパイルは1回、
# 候補評価は実行ファイルの --values-only 繰り返し。結果は
# 機械可読 JSON（候補・制約充足と違反量・評価値・評価回数・
# 停止理由）で、候補評価は既定でバッチ評価（v1.34、上記：
# 候補列を1プロセスへパイプラインし、timing の1評価費用は
# バッチ実時間の候補数割り。宣言の "batch": false で従来の
# 候補ごとプロセス起動に戻る。結果は両方式で同一で、timing
# には evaluation_mode と batch_processes が出る）。解が
# 見つからなければ infeasible_in_grid
# （グリッド内に解が無い、という主張で、解の不存在の証明
# ではない）と最小違反候補を返す。得られた値はシーンの
# 既定値等に焼き込み、探索条件は note と assert でシーンに
# 残すのが定型（評価時探索＝シーン評価のたびに解く形とは
# 区別する。IK のような動的拘束は後者、家具配置のような
# 固定値は前者）。実例は部屋に椅子1脚を置く
# examples/search_room.scene + examples/search_room.json
python3 tools/search.py examples/search_room.json
#
# 探索宣言JSONのスキーマ（v1.27で明記。未知キー・型違いは
# エラーで、綴りミスは黙って無視されない）：
#   {
#     "scene": "examples/search_room.scene",
#     "params": {"chair_x": {"min": -2.0, "max": 2.0,
#                            "step": 0.25}, ...},
#     "fixed_params": {"detail": 0.5},   // 任意、固定値
#     "time": 0.0,                       // 任意、評価時刻
#     "constraints": [{"output": "pen_furniture",
#                      "op": "<=", "value": 0.0001}, ...],
#     "objective": {"terms": [{"output": "dist_desired",
#                              "weight": 1.0}, ...]},
#     "refine": {"rounds": 2, "factor": 0.25},  // 任意
#     "max_evaluations": 20000,          // 任意、安全上限
#     "time_budget_s": 120,              // 任意、時間予算（v1.31）
#     "batch": true,                     // 任意、バッチ評価（v1.34）
#     "strategy": {"method": "grid"},    // 任意、既定 grid
#     "start_from_defaults": true        // 任意、既定値開始（v1.43）
#   }
# start_from_defaults（v1.43、実験15の摩擦：焼き込み済みの
# 姿勢から再探索するとき、random の中心候補は範囲中心で
# 現在の既定値を再発見しなければならなかった）は、シーンの
# 現在のパラメータ既定値を実行ファイルの --list-params から
# 読んで（宣言に書き写さない）候補に1つ加える。random では
# 精密化の開始点の1つ目に強制し、grid ではグリッドと並べて
# 評価する（精密化はそれが最良点ならそこから歩く）。計画
# 評価数の上限は +1。数値既定値の無いパラメータ、宣言範囲の
# 外にある既定値はエラーで、黙ってクランプしない。結果JSON
# の default_candidate に既定値候補のスコアが出るので、
# 「探索は出発点より良くなったか」が数値で読める
# params は探索対象のシーンパラメータ（min/max/step 必須、
# step > 0）。constraints は名前付き output への不等式で
# op は <= >= < > == のいずれか。objective は名前付き
# output の重み付き和で、制約を満たす候補の中で最小化する
# （weight 省略時 1.0）。refine はグリッド最良点の周りの
# パターン探索で、round ごとに刻みが factor 倍（既定0.25、
# (0,1)）に縮み、各刻みで改善する間は歩き続ける。評価回数
# は次元と地形次第で事前には読めない（max_evaluations が
# 安全上限）。候補の assert 失敗は結果の assert_failures に
# 数えるだけで実行可能性の判定には入らない（判定は
# constraints のみ。assert は焼き込み後の姿勢を固定する
# ためのもので、探索中の候補が落とすのは通常）。結果JSONは
# status（feasible / infeasible_in_grid / error）・best
# （params・objective・制約ごとの actual/violation/
# satisfied・assert_failures）・evaluations /
# grid_evaluations / refine_evaluations / feasible_count・
# elapsed_s / eval_ms_median / stop_reason・top（上位5候補）。
# 終了コードは 0=feasible、1=infeasible_in_grid、2=宣言/
# 道具エラー。--help で同じ要約が出る。
#
# 高次元ではグリッドが指数的になるため strategy random
# （v1.28）がある：
#     "strategy": {"method": "random", "seed": 1,
#                  "samples": 1200, "starts": 6,
#                  "refine_evaluations": 288}
# 初期候補は範囲中心＋ラテン超方格標本（各次元の範囲を
# 等分した層に1標本ずつ）で、自前の splitmix64 PRNG が
# シードから決定的に生成する（同じ宣言は同じ候補列を
# 再現する）。samples は必須（標本数は著者の費用判断）、
# seed 既定1、starts 既定4。最良のうち互いに離れた
# starts 個から座標パターン探索（1掃引で次元あたり2近傍。
# グリッド精密化の 3^d 近傍ではない）で精密化し、開始点
# ごとに refine_evaluations 回（既定は次元あたり48回）の
# 新規評価上限が付く。総評価回数は
# samples + starts*refine_evaluations 以下で、宣言から
# 事前に読める（上限が max_evaluations を超える宣言は
# エラー）。params の step は精密化の初期刻み、refine の
# rounds（既定3）は初期刻みの後の縮小回数。解が無ければ
# status は infeasible_in_samples（標本集合内に解が無い、
# という主張で不存在の証明ではない、終了コード1）。
# 結果JSONには strategy（planned_max_evaluations 含む）・
# sample_evaluations / refine_evaluations / starts_used が
# 出る。実例は椅子2脚を同時に置く6次元の
# examples/search_two_chairs.scene + .json（同じ刻みの
# グリッドなら約1,412万候補）。
# シミュレーションを含む探索の実例は布パラメータの
# examples/search_cloth.scene + .json（v1.30：bend／
# wind_drag／gust／stiffness／damping の5次元、t=2.0 の
# 裾形状目標。候補評価は fold を t=0 から積分するため
# 中央値170ms/評価で、チェックポイントキャッシュは
# 調整パラメータがキーに入るため候補間では効かない。
# 費用は計画上限×1評価費用で事前に見積もる）
#
# 時間報告（v1.31）：主要道具は実行時間を stderr の1行
# `time-report {"tool": ..., "total_s": ..., "phases_s": {...},
# "budget_s": ..., "warnings": [...]}` で報告する（stdout は
# 不変）。対象は dcc.py（compile/run フェーズ）・
# tools/render.py（scene_eval/render/write）・
# tools/preview_iso.py / preview_gif.py / preview_geometry.py /
# preview_splats.py（scene_eval/draw）・tools/bench.py。
# 予算は --time-budget <秒> フラグか環境変数
# DCC_TIME_BUDGET_S で宣言でき、超過は警告
# （kind: budget_exceeded、倍率付き）で終了コードは変えない。
# 予算未宣言で60秒を超えると kind: long_operation の通知が
# 出る。探索（tools/search.py）は代わりに結果JSONの timing
# オブジェクトに総時間・コンパイル時間・1評価費用の
# 中央値/平均/p95/最大・計画評価数・計画費用の見積もり
# （コンパイル＋計画評価数×中央値）・予算・警告を出す。
# 予算は探索宣言の "time_budget_s" で宣言し、見積もり超過は
# kind: estimate_exceeded、p95が中央値の5倍超は
# kind: eval_cost_skew として警告する

# シルエット比較（v1.36）：参照形状と候補形状の輪郭の差を
# 機械可読な数値で返す計測道具 tools/silhouette.py。両形状を
# 宣言した方向から直交投影し、共有フレーム（ワールド座標の
# bounds）の中で輪郭マスクにラスタ化して、ビューごとに
# IoU・Dice・面積比・重心差・bbox差（px）を返す。材質・照明は
# 入らない（opacity<=0.01 の要素・面だけ除く）。splat は面が
# 無いため対象外（splat のみのシーンはエラー）。ビューは
# 方位・仰角（度、view.camera note と同じ約束：方位0は
# カメラが +Z 側で画面右 +X・上 +Y の正面、方位90は
# カメラ +X 側で画面右 -Z、仰角90は真上で画面右 +X・上 -Z）。
# 名前付きビュー front/side/back/left/top/bottom も使える。
# 全ビュー共通の world/px スケール（bounds 最大辺÷解像度）
# なので面積 px はビュー間で比較できる。解像度は著者の
# 費用・精度判断（96×96 の IoU は約1%刻みの計測で、正確な
# 面積ではない）。注意：粗い解像度では寸法誤差が画素に
# 埋もれて IoU が 1.0 に飽和し、探索が量子化に乗ることが
# ある（実験15：res96 で屋根幅が約2%小さいのに top IoU
# 1.0）。探索の最終段は解像度を上げて測り直すこと。
# フレームは著者が宣言するのが原則で、
# 候補ごとに自動フィットすると測るべき寸法・位置の誤差が
# 正規化で消える。CLI は --bounds 省略時に参照形状の
# bounds を10%広げたフレームを使う（候補からは導かない）
python3 tools/silhouette.py \
  examples/search_silhouette_target.scene \
  examples/search_silhouette.scene \
  --bounds -1.15,0,-0.8,1.15,1.35,0.8 \
  --views front,side,top --resolution 96 \
  --mask-out build/silhouette_baked
# -> JSON {views: {front: {iou, dice, area_ratio,
#    centroid_delta_px, bbox_delta_px, ...}, ...}, iou
#    (重み付き平均), loss}
# --mask-out は <prefix>_<view>.png の重ね合わせ
# （参照のみ緑・候補のみマゼンタ・重なり灰）を書く。
# 目視用で、計測は JSON の方。終了コードは成功0
# （IoU が低いのは計測結果でエラーではない）、道具・
# シーンエラー2
#
# 数値探索への接続：探索宣言に "silhouette" を足すと、
# 形状差分が評価関数になる。参照形状は1回だけ生成して
# マスク化し（target_scene 省略時は探索対象シーン自体、
# target_params は fixed_params への上書き）、候補評価は
# 形状出力そのものが計測対象なので --values-only を外して
# 走り、候補ごとに silhouette_iou（ビュー重み付き平均）・
# silhouette_loss（1-IoU）・silhouette_iou_<view> が合成の
# 名前付き output として注入される。制約・評価関数は通常の
# 名前付き output と同じに読む：
#     "silhouette": {
#       "target_scene":
#         "examples/search_silhouette_target.scene",
#       "views": ["front", "side", "top"],
#       "resolution": 96,
#       "bounds": [[-1.15, 0, -0.8], [1.15, 1.35, 0.8]]},
#     "constraints": [{"output": "silhouette_iou",
#                      "op": ">=", "value": 0.8}],
#     "objective": {"terms":
#       [{"output": "silhouette_loss", "weight": 1.0}]}
# bounds は必須（フレームは著者の宣言）。views は名前か
# {name, azimuth, elevation, weight}。結果JSONには
# silhouette 情報（対象・ビュー・解像度・フレーム・参照
# 三角形数・準備時間）が付き、1評価費用には形状出力の
# パースと候補ラスタ化が含まれる（timing で読める）。
# 実例は参照急須へのパラメトリック急須の近似
# examples/search_silhouette.scene + .json（6次元、
# 1,168評価・約49秒・中央値40ms/評価、IoU 0.629→0.951。
# 候補族が参照より貧しいため最適でも IoU<1 で、その上限
# 自体が「この族でどこまで寄るか」の報告になる）

# 深度・法線の診断比較（v1.37）：シルエットの制限は
# 輪郭に出ない内側（凹凸・レリーフ）を測れないこと。
# 同じ直交投影フレームで可視表面（カメラに最も近い面）の
# 深度マップ（カメラ向き座標、ワールド単位、大きいほど
# 近い）と法線マップ（幾何法線をカメラ向きに反転）も
# ラスタ化し、両形状が覆う画素について深度差の
# MAE・RMSE・最大・符号付き平均（候補−参照、正は候補が
# 近い）と法線の平均角度を返す。無次元化した
# depth_loss（MAE÷フレーム最大辺）と normal_loss
# （平均 1−dot）の重み付き和が surface_loss。覆う範囲の
# 食い違いはシルエット IoU の計測のままで、二重に数えない
# （重なり画素が無い場合は depth_mae 等が null、
# surface_loss は重みの和）。CLI は --surface で有効化し、
# --map-out <prefix> で深度差ヒートマップ（白=同深度、
# 赤=候補が近い、青=候補が遠い）と法線マップ PNG を書く
python3 tools/silhouette.py \
  examples/search_surface_target.scene \
  examples/search_surface.scene \
  --bounds -1.1,-0.8,-0.35,1.1,0.8,0.35 \
  --views front --surface \
  --map-out build/search_surface_baked
# 由来パス群別の内訳（v1.43、実験15の摩擦：正面の法線
# 平均角14.9度がどの部品由来か数値だけでは特定できな
# かった）：--surface の JSON はビューごとに
# surface_by_group（候補の由来パス群ごとに重なり画素数・
# share・深度MAE・符号付き平均・法線平均角・群の
# surface_loss と contribution＝share×群loss、寄与の大きい
# 順）と、ビュー重み付き平均の寄与の集計 surface_by_group
# を返す。寄与の合計は surface_loss に一致する。帰属は候補
# 側の部品（著者が直す側）で、参照側の構造とは対応付け
# ない。遮蔽されて見えない群は現れない（その誤差は
# シルエットの計測）。石灯籠の実測では正面の誤差の約44%が
# lantern/plinth（法線48.4度・深度MAE 0.134m）に帰属した。
# 探索宣言では silhouette の中に "surface": true
# （または {"depth_weight": w, "normal_weight": w}）を
# 足すと、depth_loss / normal_loss / surface_loss
# （ビュー重み付き平均）と depth_mae_<view> /
# normal_angle_<view> / surface_loss_<view>、さらに群別
# 寄与 surface_contrib_<group>（パスを [A-Za-z0-9_] に
# 正規化、合計は surface_loss）が合成 output
# として追加注入される。部品ごとの表面誤差だけを評価関数
# や制約にできる。実例は額縁の中のレリーフ
# examples/search_surface.scene + .json：正面シルエットは
# つまみによらず IoU 1（額縁が輪郭を決める）で、内側の
# 膨らみ4つまみを正面の深度・法線だけで探索し、
# 787評価・約19秒（中央値23ms/評価）で
# surface_loss 0.0766→0.00022、参照の膨らみ
# （x=0.3, y=0.15, r=0.45, h=0.3）をほぼ復元した。
# 側面・上面の輪郭は膨らみの断面を見るので、宣言は
# あえて正面のみ（参考写真1枚の状況）

# 曲率・連続性の診断（v1.39）：シルエット・深度/法線が
# 「参照との差」を測るのに対し、こちらは参照なしで形状
# 自体の曲面品質を測る計測道具 tools/curvature.py。
# 人間モデラーが Alias のゼブラ解析で見ている
# 「滑らかであるべき所が滑らかか、鋭い辺は意図的か」を
# 機械可読な数値にする。由来パス群ごとに返す：
#   G0: 位置溶接（--weld-eps、既定1e-6）後の開いた辺・
#       非多様体辺・退化面。生成操作のインデックス継ぎ目は
#       位置が一致すれば隙間ではない。位置の隙間は開いた辺
#   G1: 多様体辺の二面角（面法線のなす角、平らで0、箱の
#       角で90）の平均/p50/p95/最大（辺長重み付き平均）と、
#       --sharp-deg（既定30）超の鋭い辺の本数・長さ・
#       長さ割合
#   曲率: 頂点の角度欠損（積分ガウス曲率。閉じた種数0の
#       成分ごとに合計4πが検算になる）と、余接ラプラシアン
#       平均曲率の大きさ |H|（1/ワールド単位、半径Rの球で
#       約1/R）。面積重み付き平均/p50/p95/最大。境界頂点と
#       群境界の頂点は除く（境界では曲率が定義できない）
#   G2代理: 曲率変動 curvature_variation（隣接頂点との
#       |H| 差の面積重み付き平均）と平均|H|で割った
#       正規化値。二面角が小さくても折れ・うねりがあると
#       大きい。G2の証明ではなく代理で、分割数を変えると
#       全数値が動くので、宣言した面数予算での比較に使う
# 意図の宣言が要点：鋭い辺は滑らかさ意図の場所でのみ欠陥
# なので、シーン側 note 規約（view.camera / material.
# shader と同じ形）で宣言する：
#   note "surface.intent"
#     "smooth=vase/body sharp=vase/lip,pedestal";
# パスは由来パスの接頭辞（セグメント境界一致）。smooth 群
# の合格は「内部辺の p95 二面角 <= sharp-deg かつ鋭い辺の
# 長さ割合 <= 0.02」、sharp 群は「内部に sharp-deg 超の
# 折れが実在する」。群をまたぐ境界辺は boundary_edges /
# boundary_max_dihedral_deg として別に返し、どちらの群の
# 判定にも入れない（部品同士の意図的な角は境界に住む）。
# 部分指定（v1.43、実験15の摩擦：回転体の軸は側面が滑らか
# でキャップ縁が意図的な90度という混合部品で、単一宣言が
# できなかった）：パスにセレクタ path#cap / path#side を
# 付けると、群を面法線とワールドYのなす角で分割する
# （#cap は |normal.y| >= cos45度、#side はその残り。
# Y軸回転体・円柱のキャップと側面）。混合部品は
# "smooth=lantern/shaft#side sharp=lantern/shaft#cap" と
# 宣言する。smooth セレクタは選択部分の内部辺だけを判定し
# キャップ縁は数えない。sharp セレクタは同じ群の残りとの
# 継ぎ目の折れも認める（境界辺は群内スコープで
# boundary_sharp_edges として数える）。セレクタはワールドY
# 基準なので、Y軸から回した部品は由来パスを分けること。
# 全体パス宣言とセレクタ宣言が関連パスで重なるのは曖昧と
# してエラー。石灯籠の軸はこれで宣言でき、意図13件全合格
# （側面 p95 9.0度、キャップ継ぎ目90度×80辺）
# CLI の --smooth/--sharp で追加宣言、--no-intent-notes で
# note 無視。未知キー・重複宣言・面に一致しないパスは
# 道具エラー（綴りミスを黙って測らない）。意図判定の
# 不合格は計測結果で終了コード0、道具・シーンエラーは2。
# instance の箱は要素名、geometry は由来パス（無ければ
# geometry 名）で群になる。instanced ブロックは展開され
# 内部の由来パスは残らない（制限）。splat は面が無いので
# 対象外
python3 tools/curvature.py examples/curvature_vase.scene \
  --zebra-out build/curvature_vase_zebra.png
# --zebra-out はゼブラ診断 PNG（直交投影、鋭い辺をまたが
# ない滑らか法線で反射方向の縞を描き、意図的な折れでは縞
# が曲がらず途切れる。鋭い辺は赤。--zebra-view az,el /
# --zebra-resolution / --zebra-stripes）。目視用で、計測は
# JSON の方。実例は Bezier 花瓶（滑らかな胴 p95 12.3度・
# 鋭い辺0、唇の折れ70度×48辺、台座90度、意図3件合格、
# 角度欠損合計25.13=2成分×4π）

# ブラウザプレイグラウンド（v0.65）：単一HTMLを生成する。
# Wasmモジュール（base64埋め込み）とホストJSだけの自己完結
# ファイルで、外部リクエストなしに file:// で開ける。
# パラメータUIはモジュールの dcc_param_* メタデータから
# 生成される（範囲付き f32/i32 はスライダー＋数値入力、
# 範囲なしは数値入力、bool はチェックボックス、vec3 は
# 成分数値入力＋カラーピッカー。カラーピッカーは線形RGBへ
# 変換して書く）。変更のたびに dcc_set_param（範囲外は
# 評価せずエラー表示。クランプしない）＋ dcc_eval(t) で
# 再評価し、数値出力をパースして等角投影プレビューを描く。
# 描画は WebGPU（WGSL、深度バッファ付き、不透明／透明は
# 別ドロー、材質色・透明・発光対応。v0.79）が既定で、
# WebGPU 非対応・初期化失敗・デバイス喪失時は Canvas 2D
# （画家アルゴリズム、preview_iso.py のSVG方式相当。
# 形状名パレット＋ハッシュ色も同じ）にフォールバックする。
# どちらで描いているかはページ上部に表示される。
# instance（箱。instanced の束縛要素はプロトタイプ実体を
# 展開、v1.13。部分塗り・鏡像・空束縛もベイク意味論通り）・
# geometry（面）・splat（円盤近似）が対象で、
# assert/require 失敗・output・note も表示する。時刻スライダー
# （0〜10秒）と再生、ドラッグ回転・ホイールズーム・
# ダブルクリック視点リセット、既定値リセット、全体表示付き。
# シーンプログラム本文も埋め込む（--no-source で省略。
# import 先は含まない）。既定出力
# build/<シーン名>_playground.html、-o で変更可。
# コンパイラはブラウザに入らず、パラメータ変更で再コンパイル
# はしない（評価のみ）。構造化出力は将来課題
# （現在の最大規模での再実測と導入条件は DESIGN v1.12 節。
# ホストは host_write チャンクを溜めて一括デコードし、
# パースは単一空白 split の高速経路）。
# 数値出力が正で、プレイグラウンドはそのビュー
python3 tools/wasm/playground.py examples/scene_params.scene

# 材質シェーダ（v1.21 木目、v1.35 シーン側規約＋石）：
# シーンの material.shader note（上記規約）で指定された
# 由来パス接頭辞／形状名の要素は、基底色を WebGPU
# プレビューがフラグメント単位で位置→色の式（wood_factor /
# stone_factor 相当、WGSL は tools/wasm/material_shader.py が
# 生成）から再計算する。生成時に --values-only 評価から
# note を読むので、宣言のあるシーンはフラグ無しでよい。
# --material-shader は note を上書きする1指定、
# --no-material-shader は note の無視。整数格子ハッシュは
# ランタイムと同一なので、要素中心では生成時材質色と
# 一致する。Canvas 2D フォールバックは同じ式を面中心で
# 評価する近似。数値出力・レンダラ・書き出しは平坦色のまま
python3 tools/wasm/playground.py examples/material_shader.scene

# 構造的差分（v0.21、剛体グループ対応付け v0.29）：2シーンを実行し、
# instance行を完全名（由来パス＋形状名。パス無しは形状名のみ、
# 名前なしは (none)）をキーに比較する。分類は unchanged /
# moved-group（剛体グループ移動）/ moved（平行移動の差分付き）/
# renamed（同一親パス＋同一トランスフォームの名前違い）/ added /
# removed。対応付け規則：まず eps 内で一致する同名同士を不変として
# 対応付け、次に剛体グループ（同じ祖先パス配下の残り要素の過半数が
# 共通の剛体変換＝回転＋平行移動で同名要素に写る場合。2要素以上、
# 同点の別変換がある場合は曖昧として取らない）を moved-group として
# 対応付け、残りは最近傍で対応付けて moved、余りは added/removed。
# moved-group 行は部品原点の重心移動 delta と、回転があれば
# rotation（ラジアン）/ axis を出す。グループ内の一部だけが
# 非剛体に変わった部品はグループに入らず個別に moved になる。
# summary の moved 件数はグループ内要素を含み、従来形式のまま。
# 等距離の候補が複数ある対応付けには ambiguous-match と付く
# （識別子の回復ではなく規約であることの明示）。instanced の
# プロトタイプ定義も形状名ごとの多重集合で比較する（v1.14。
# eps 内一致を先に対応付け、残りは prototype-changed で
# paint 範囲・面数・頂点数・材質表・パス表・maxdiff の内訳付き、
# 余りは prototype-added/removed。要素の束縛だけが付いた／
# 外れた場合は binding-changed。summary に binding-changed /
# prototypes-changed が非零のときだけ付く）。--by-name で
# 名前ごとに集計、--show-unchanged で不変要素も列挙、--eps で
# 許容誤差（既定1e-6、行列要素の最大絶対差。プロトタイプの
# 頂点・材質・UVにも同じ eps）、--time は両側共通。
# 終了コード：差分なし0、差分あり1、使い方・ビルドエラー2。
# assert失敗は警告を出して差分は続行する。geometry/splat行は
# 差分対象外（件数を note 行で知らせる）
python3 tools/diff_scenes.py examples/override_base.scene \
  examples/override.scene
# renamed room/desk/desk_top -> room/desk/desk_top_walnut
# moved room/chairs/chair1/back_post delta 0 0.225... ...
# added room/rug_red ... / removed room/rug ...
# summary unchanged 58 moved 8 renamed 1 added 1 removed 1

# 等角投影プレビュー（PNG。形状名で色分け、--hide 名前,名前 で除外）
python3 tools/preview_iso.py examples/chair.scene -o build/chair_iso.png

# レイトレーシング・レンダ（v0.15。透視投影、影付き方向光＋半球環境光＋
# Blinn-Phong、地面プレーン、適応的2x2スーパーサンプリング。照明・
# カメラ既定値・サンプリングが固定で決定的（同一シーンは同一バイト）。
# --gi N（v0.71、既定0＝オフ）で1バウンス拡散間接光：シェーディング点
# ごとにコサイン重み半球サンプルN本の決定的推定（固定Hammersley列＋
# 位置ハッシュ回転）で、発光部品が周囲を照らし、色移りと隅の遮蔽が
# 出る。有効時は半球環境光項を推定に置き換える。v0.93からは発光成分
# だけ、不透明な発光三角形を明示的に狙うサンプルN/2本（面積×発光最大
# 成分に比例して三角形を選び、面上の一点への可視判定）をMIS
# （balance heuristic）で半球側と合成する。小さい発光面の寄与の
# 分散が下がり、発光エネルギーは二重に数えない。発光部品の無い
# シーンでは従来の半球推定そのまま。費用は画素数×Nにほぼ比例
# （realistic_room 400x300 ss=1 で gi=16 が約49秒）ので節目の最終画
# 向け。gi=16でも色移り・遮蔽側の粒状ノイズは残り、64でかなり均る
# --bloom S（v0.82、既定0＝オフ）でブルーム：トーンマップ前の
# 線形HDRで輝度が --bloom-threshold（既定1.0）を超えた分を分離し、
# --bloom-radius（既定16px、最大のぼかしσ）までの4オクターブを
# ぼかして強度Sで加算する決定的後処理。発光部品と硬いスペキュラ
# だけが滲み、通常の被照面は既定閾値では滲まない。S=0.5前後が
# 控えめな出発点。--bloom 0 と全画素より高い閾値は既定と
# バイト同一。費用は800x600で約0.4秒
# 既定カメラは azimuth 35度・elevation 24度・fov 40度で、+X/+Z側の
# 象限からシーン中心を見る（距離は全体が収まるよう自動決定。
# --distance はシーン中心からの距離）。地面プレーンは
# y = min(0, シーン下限) の市松模様で、背景は半球環境色。
# シーン側の地面を y=0 ちょうどに置くと同一平面で競合する
# ため、上面を僅かに上げるか --no-ground を使う（実験13）。
# 推奨カメラ・太陽・空色はシーン側の view note 規約
# （v1.23、上記「推奨カメラ・日照・空」）で宣言でき、
# 明示フラグが優先する。空ドームの造形は無く、遠景は
# 淡色のシルエット部品で表すのが現状の上限。
# 室内シーンでは +X/+Z 側の壁を省くか、--azimuth で視点を回すこと
# （実験3で確認）。明示材質（v0.37）があれば色・粗さ・透明を
# 反映し、無い要素は形状名パレット＋未知の名前はハッシュ色。
# 既定出力 build/<シーン名>_render.png、800x600。-o で出力先変更可。
# --azimuth/--elevation/--distance/--fov/--width/--height/--ss/--time/
# --gi/--bloom/--no-ground/--no-shadow で調整。instances（箱）とgeometry（メッシュ、
# スムース法線）が対象で、splatsは描かない（preview_splats.py を使う）。
# 数値出力が正で、レンダはそのビュー
python3 tools/render.py examples/chair.scene
python3 tools/render.py examples/geometry.scene --azimuth 60
# glTF入力（v0.88）: ベイク済みGLBをテクスチャサンプリングで
# 描き、面材質版と見比べる。継ぎ目は割り当て時に分割済み
# （v0.89）でフラグ不要。旧UVのGLBには --texture-wrap-u
python3 tools/render.py build/uv_projections_globe_baked.glb
python3 tools/render.py build/uv_projections_crate_baked.glb

# アニメーションGIFプレビュー（instances・instanced展開・
# geometry出力のすべてを描く。v1.15でgeometry主体シーンも対象）
python3 tools/preview_gif.py examples/pendulum.scene
python3 tools/preview_gif.py experiments/exp_m_karakuri.scene --frames 49 --dt 0.25
# 出力先は -o（既定 build/<シーン名>.gif）、--strip で
# フレーム帯PNGも出せる
python3 tools/preview_gif.py examples/pendulum.scene -o build/pendulum.gif --strip build/pendulum_strip.png

# シミュレーション（二重振り子）: 任意時刻評価とキャッシュ統計
python3 dcc.py run examples/double_pendulum.scene --time 10 --sim-stats
python3 dcc.py run examples/double_pendulum.scene --time 10.5 --sim-stats
python3 tools/preview_gif.py examples/double_pendulum.scene --frames 192 --dt 0.0416667

# USD（USDAテキスト）エクスポート。既定の出力先は build/<シーン名>.usda
python3 tools/export_usd.py examples/stairs.scene
python3 tools/export_usd.py examples/pendulum.scene --frames 96 --dt 0.0416667
# コリジョン（v0.53、オプトイン）: UsdPhysicsを付ける。
# 除外は形状名／由来パス接頭辞、approxはgeometry Mesh用
python3 tools/export_usd.py examples/materials.scene --collision --collision-exclude glass

# glTF 2.0エクスポート（v0.47）。既定はGLB単一ファイル
# build/<シーン名>.glb、-o *.gltf でJSON＋兄弟.bin。
# 座標は変換なし（右手系Y-up・メートル・列優先で一致）。
# 由来パスはノード階層、葉は単位箱メッシュ（材質ごとに共有）、
# geometryは材質ごとにプリミティブ分割、材質はPBR
# metallic-roughness（metallic 0、透明はalphaMode BLEND）。
# フレーム列はTRSチャネル（行列分解、せん断は落ちる）＋
# 動くgeometryはモーフターゲット。同一性が安定しない
# フレーム列はエラー。splatsは対象外
python3 tools/export_gltf.py examples/materials.scene
python3 tools/export_gltf.py examples/pendulum.scene --frames 96 --dt 0.0416667
# コリジョン（v0.53）: extras規約（llvm_dcc_collision）。
# 選択意味論はUSDと共通。素のインポータはextrasを無視する
python3 tools/export_gltf.py examples/materials.scene --collision --collision-exclude glass

# テクスチャベイク（v0.72）: UV付きgeometryの面材質をPNGに焼き、
# 材質1個のGLB＋PNGを出す（既定 build/<シーン>_<geometry>_baked.*）。
# -o out.usda では同じベイクがUSDA＋PNG群になる（v0.91、
# UsdUVTexture接続、assetパスはUSDAからの相対）。
# 円筒・球の継ぎ目は割り当て時に分割済み（v0.89）でフラグ不要。
# --wrap は分割されていない旧UV向け。粗さ・発光がばらつけば
# metallicRoughness / emissive テクスチャも焼く（v0.86）
python3 tools/bake_texture.py examples/texture_bake.scene --geometry floor --size 512
python3 tools/bake_texture.py examples/texture_bake.scene --geometry vase --size 256
python3 tools/bake_texture.py examples/texture_bake.scene --geometry panel --size 256
python3 tools/bake_texture.py examples/uv_projections.scene --geometry globe --size 512 -o build/globe_baked.usda

# ジオメトリ：プレビュー（フラットシェーディング＋Zバッファ）と
# OBJエクスポート（既定 build/<シーン名>.obj）
python3 tools/preview_geometry.py examples/geometry.scene
python3 tools/export_obj.py examples/geometry.scene

# ガウシアンスプラット：プレビュー（楕円投影＋深度ソート＋ブレンド）と
# 3DGS形式PLYエクスポート（既定 build/<シーン名>.ply、--ascii も可）
python3 tools/preview_splats.py examples/splats.scene
python3 tools/export_ply.py examples/splats.scene

# IK：2ボーンの腕と6セグメントチェーンが動く目標を追う
python3 tools/preview_gif.py examples/ik.scene --frames 120 --dt 0.0416667
```

出力形式（機械可読な行形式）：

```text
instance <name> <16 floats>     // 名前なしの場合は instance <16 floats>。
                                // 由来パス付きでは <path>/<shape>（v0.20）
material <r> <g> <b> <opacity> <roughness> [<er> <eg> <eb>]
                                // 材質を持つ要素のみ、直前の instance 行に
                                // 対して出る（v0.37）。色・発光は線形RGB。
                                // 発光三つ組は非ゼロのときだけ付く
                                // （v0.57。発光なしは従来とバイト同一）
geometry <name|(none)> <vertex_count> <face_count>
geometry_material <r> <g> <b> <opacity> <roughness> [<er> <eg> <eb>]
                                // 材質テーブル要素ごと、ヘッダ直後
                                // （v0.38。テーブルが空なら出ない。
                                // 発光三つ組は非ゼロのときだけ、v0.57）
vertex <x> <y> <z> [<u> <v>]    // 頂点数だけ続く。UV属性が
                                // ある場合のみ u v が付く（v0.72。
                                // glTF規約：(0,0)=左上、v下向き）
geometry_path <path>            // パス表要素ごと、材質表の後
                                // （v0.75。表が空なら出ない）
face <a> <b> <c> [<material_slot> [<path_slot>]]
                                // 面数だけ続く（0始まりインデックス）。
                                // 材質スロット（-1=なし）は材質表か
                                // パス表がある場合に第4要素として
                                // 付き、パススロット（-1=なし）は
                                // パス表がある場合のみ第5要素
instanced <prototype_count> <element_count>
                                // 共有表現ブロック（v0.98）。
                                // 続いて prototype_count 個の
                                // プロトタイプ定義と element_count
                                // 個の要素行
prototype <shape> <vertex_count> <face_count>
prototype_paint <path>          // 部分塗り束縛のみ（v1.02）。
                                // 要素材質はこの内部パス以下の
                                // 面にだけ適用される
prototype_material <r> <g> <b> <opacity> <roughness> [<er> <eg> <eb>]
prototype_path <path>           // 内部パス表（材質表の後）
prototype_vertex <x> <y> <z> [<u> <v>]
prototype_face <a> <b> <c> [<material_slot> [<path_slot>]]
                                // geometry ブロックと同形だが
                                // キーワードが別（旧パーサが直前の
                                // geometry と誤認しないため）
instance <name> <16 floats>     // 要素行は通常の instance 行
                                // （material 行の付き方も同じ）。
                                // 形状名（最終セグメント）が束縛
                                // されていればプロトタイプ実体、
                                // 無ければ箱。空束縛の要素は出ない
splat <px py pz> <cxx cxy cxz cyy cyz czz> <opacity> <r g b>
                                // 共分散は対称行列の上三角、opacity/colorは線形値
output f32 <v>  /  output i32 <v>  /  output bool <0|1>
output <名前> <型> ...            // 名前付き出力（v1.25）
output vec3 <x> <y> <z>
output mat4 <16 floats>
output frame <16 floats>            // 接続フレーム（v0.60）
output shape <name>             // 形状名の値（v0.51）
output path <path>              // 由来パスの値（v0.52）
assert ok "ラベル"  /  assert FAIL "ラベル": <左辺> <演算子> <右辺> is false
assert ok line=N  /  assert FAIL line=N   // ラベル無しの場合
require FAIL <compound> "ラベル": <左辺> <演算子> <右辺> is false
                                // 前提条件違反（v0.43。成立時は無音、
                                // 同じ箇所は1実行1行）
note [target] <key> "<text>"    // 意味的注釈（v0.39）。文の位置に出る。
                                // --summary 末尾に summary note として
                                // 重複排除して再掲される
frame <i> t=<t>                 // フレーム列評価の各フレーム冒頭
summary instances <n>           // 以下 --summary 指定時のみ
summary shape <name> <count>    // 形状名（最後のセグメント）ごとの個数
                                // （出現順、名前なしは (none)）
summary bounds_min <x> <y> <z>
summary bounds_max <x> <y> <z>
summary splats <n>              // 以下スプラット出力がある場合のみ
summary splat_bounds_min <x> <y> <z>
summary splat_bounds_max <x> <y> <z>
summary geometries <n>          // 以下ジオメトリ出力がある場合のみ
summary geometry_vertices <n>
summary geometry_faces <n>
summary geometry <name> <verts> <faces>
                                // 出力ジオメトリごとの内訳（v0.78、
                                // 出力順、名前なしは (none)）
summary geometry_path <path> <faces>
                                // 由来パスごとの面数集計（v0.78）。
                                // パス付き面がある場合のみ。パスなし
                                // 面が残れば (none) 行が付き、合計は
                                // geometry_faces に一致する
summary geometry_bounds_min <x> <y> <z>
summary geometry_bounds_max <x> <y> <z>
summary instanced_prototypes <n>
                                // instanced 出力がある場合のみ
                                // （v0.98）。共有プロトタイプ数
summary instance_faces <n>      // instances は単位箱で1個12面（v0.78）。
                                // instanced の束縛要素はプロトタイプ
                                // 面数で数える（v0.98、展開後の面数）
summary total_faces <n>         // instance_faces + geometry_faces。
                                // レンダラが描く面数（splats は含まない）
overlap-check [frame <i>] groups <n> elements <n>
                group-pairs-checked <n> eps <eps>
                                // 以下 --check-overlap 指定時のみ、末尾に追加。
                                // elements は比較対象の要素数（instances＋
                                // geometry連結成分、v0.96）。--overlap-by-path
                                // 指定時は grouping path-depth <深さ>、
                                // splats 出力時は splats-unchecked <n> が付く
overlap <nameA> <nameB> pairs <n> penetration <p> depth <x> <y> <z>
                                // epsより深い侵入のあるグループ対（深い順）。
                                // pairsは該当要素ペア数、depthは最深ペアの軸ごと侵入。
                                // パス粒度では name は由来パス接頭辞
overlap-check [frame <i>] result <n> overlapping group pair(s)
                                // パス粒度では末尾に (internal <a>, cross <b>)
overlap-check [frame <i>] result no-targets (...)
                                // 比較する要素ペアが無い場合（v0.96）。
                                // 出力された個数と ignore 後の要素数を併記し、
                                // 全フレームで空虚なら終了コード2
```

mat4 の16個は列優先（平行移動は13〜15番目、0始まりで12,13,14）。

プレビューの注意：等角投影は +X が画面右下、+Z が画面左下、+Y が上
（正面は +X/+Z 側から見る形）。色は形状名から決まる（既知の名前は
パレット、それ以外は名前のハッシュ色なので `book_red` が赤とは限らない）。
PNG/GIF描画はピクセル単位のZバッファ（面内の深度を補間）で、
大きな板状部品が手前の小さい部品を覆う誤描画は起きない。
SVG出力のみ面中心の画家アルゴリズムで、その誤描画がありうる。
数値出力が正で、プレビューは
目視確認用。遮蔽が邪魔な部品は `--hide 名前` で除外できる。

USDエクスポートの写像（ジオメトリ）：geometry 値は `/World`
配下の Mesh プリムになる（points / faceVertexCounts（全て3）/
faceVertexIndices / subdivisionScheme="none" / displayColor は
名前色）。フレーム列では points が timeSamples になり、
トポロジ（頂点数・面数・インデックス）がフレーム間で変わると
エラー。OBJエクスポートはグループ（`o 名前`）＋頂点＋
頂点平均のスムース法線＋面で書く。どちらも数値出力が正で
ビューに過ぎない（実ビューアでの表示確認は未実施）。

USDエクスポートの写像（インスタンス）：`/World`（defaultPrim、`metersPerUnit = 1`、
`upAxis = "Y"`）配下に形状名ごとのグループ（Scope）を置き、部品ごとに
Xform（`xformOp:transform` に行列）＋子Cube（`size = 1` の単位箱、
色はプレビューと同じ形状名色）を出す。行列はUSDの行ベクトル規約へ
転置される。形状名の `.` / `-` はプリム名では `_` に置換され、
衝突時は `_2` 等が付く（元の形状名は復元できない）。
`--frames N --dt D` では各部品の変換が timeSamples（timeCode 0..N-1、
`timeCodesPerSecond = 1/D`）になる。フレーム間で部品数・形状列が
変わるシーンはエラー。assert失敗時は書き出さない。
数値出力が正で、USDAはそのビュー。v0.26で実USD実装（pxr、
usd-core 26.11）で開けること・行列/timeSamples/Meshが数値出力と
一致することを検証済み（tests/test_usd_pxr.py）。レンダラでの
表示（Storm等での描画）自体は未実施。

コリジョン写像（v0.53、両エクスポータ共通）：`--collision` は
オプトインで、既定出力は従来通り。対象は全instance／geometryで、
`--collision-exclude PATTERN`（繰り返し可、`--collision` を含意）
が形状名（由来パスの最終セグメント）完全一致、または由来パスが
パターン自身か `PATTERN/` 配下（セグメント境界・根アンカー）の
部品を除外する。geometryは名前で同じ規則、無名部品は `unnamed`。
透明材質は自動除外しない（ガラスも当たる。通す場合は明示除外）。
USDではinstanceのCubeに `PhysicsCollisionAPI`＋
`physics:collisionEnabled = true`（Cube自体が正確な箱コライダ。
`PhysicsMeshCollisionAPI` はMesh専用のため付けない）、geometryの
Meshに両API＋ `physics:approximation`（`--collision-approx`、
既定 `none`＝三角形メッシュそのまま。他に `convexHull` /
`convexDecomposition` / `boundingSphere` / `boundingCube` /
`meshSimplification`、未知トークンはエラー）。glTFには標準の
コリジョン拡張が無いため extras 規約：シーンに
`extras.llvm_dcc_collision = {"version": 1}`、各葉／geometry
ノードに `{"enabled": bool, "shape": "box"|"mesh"}`（geometryは
`"approximation"` も）。除外ノードも `enabled: false` を明示する。
素のUnity/UEインポータはextrasを無視するので、glTF側は取り込み
プラグイン前提。実UE/Unityエディタへの取り込みは未検証。
instanced 要素のコリジョンは、USD では共有プロトタイプ Mesh
バリアント側に API が付き、衝突有無でバリアントが分かれる
（要素プリム自体には付かない。UE インポータが instanceable
参照から要素ごとのコライダを作るかは未検証）。glTF では束縛
要素の extras shape が `"mesh"`（approximation 付き）、未束縛は
`"box"`。

共有表現の写像（v0.98）：glTF は（プロトタイプ×材質上書き）
ごとに共有メッシュ（アクセサは上書きバリアント間で共有。
プリミティブは実効材質×内部パスで分割し、内部パスは
`extras.llvm_dcc_path` に入る。完全な識別はノードの由来パス＋
内部パス）。要素ノードは由来パスの階層位置に置かれ、静的は
行列そのまま（シアー・鏡像もそのまま）、フレーム列は TRS
チャネル（シアーは落ちる、既存契約）。USD は
`/World/Prototypes` 配下に（プロトタイプ×材質上書き×衝突有無）
ごとの Xform＋Mesh を置き、要素は instanceable な Xform が
それを参照して `xformOp:transform`（フレーム列は timeSamples）を
持つ。PointInstancer／EXT_mesh_gpu_instancing は採用していない
（TRS 配列形式で一般 mat4 と要素識別が落ちるため。判断と実測は
DESIGN v0.98）。

スプラットプレビューは等角投影で共分散を2Dに投影し（Σ2 = J Σ J^T）、
深度ソートしてアルファブレンドする検証用表示（透視投影なし、
視点依存のSHなし、3σで打ち切り）。PLYエクスポートは3DGSの保存規約
（opacityはlogit、scaleはlog σ、色はSHのDC係数
`(color - 0.5) / 0.28209479`、回転はクォータニオン wxyz、
プロパティ順は x y z nx ny nz f_dc_* opacity scale_* rot_*）で書く。
SHは0次（f_rest_* なし）のみ。数値出力が正で、PLYはそのビュー
（実ビューアでの表示確認は未実施）。

## エラー例

コンパイルエラーは `ファイル:行:列: メッセージ` 形式で出る。例：

- 未知の名前：`unknown name 'ofset' (did you mean 'offset'?)`
  （近い候補があれば提示される）
- ポート忘れ：コンパウンド結果をそのまま instance に渡すと
  `instance expects a mat4 transform or an instances value, got outputs
  of compound 'place'; select an output port ('.m')` のように候補が出る
- スプラットの出し間違い：`instance` 文に splats 値を渡すと
  `instance statement does not emit a splats value; use 'splats <expr>;'`
- ジオメトリの出し間違い：同様に
  `instance statement does not emit a geometry value; use 'geometry <expr>;'`
- 型不一致：`operator '+' does not apply to f32 and vec3`
  （コンパウンド結果が相手なら `; select an output port ('.parts')`
  の候補提示付き）、
  `if branches must have the same type: ...`
- 形状名：`invalid shape name 'my leg': use letters, digits, '_', '.', '-'`。
  形状名でない値を渡すと
  `instances_one expects a shape name (a string literal or a shape
  value), ... got mat4`。path 値を形状名の場所に渡すと
  `... got path; a provenance path is not a shape name ...`
- 由来パス：`invalid provenance path 'room//chair1': segments of
  letters, digits, '_', '.', '-' joined by '/' ...`（空セグメント・
  空白等）。パスでない値を渡すと
  `instances_filter_path expects a provenance path (a string
  literal or a path value), ... got f32`。shape 値をパスの場所に
  渡すと `... got shape; a shape name is not a provenance path ...`
  （1セグメントのリテラルを let で束縛すると shape になるため、
  path として渡す場合はリテラルを直接書く）
- 注釈：`duplicate note 'window_side': one note per (target, key) ...`、
  `invalid note key 'window side': ...`、コンパウンド内の note は
  `'note' is a scene statement, not a compound statement: ...`
- 前提条件：scene 内の require は
  `'require' is a compound statement ... use 'assert' ...`、
  bool でない式は
  `require in compound 'f' expects a bool precondition, got f32`
- シャドウイング：`collect variable 'i' shadows an existing name`、
  入れ子ブロックからの再束縛
  `'x' is already defined in an outer scope (shadowing is not
  allowed)`、型が変わる逐次再束縛
  `rebinding 'x' changes its type from f32 to vec3; ...`（v1.03。
  同一ブロック内の同型の逐次再束縛は許可）
- 循環：コンパウンド呼び出し循環・import循環は経路付きで報告される
- 名前付き引数：未知ポート
  `compound 'chair' has no input port 'seat_width' (did you mean
  'seat_w'?); input ports are seat_w, seat_d, seat_h, back_h`、
  重複 `input port 'seat_w' of compound 'chair' is given twice`、
  不足 `call to compound 'chair' is missing argument(s) for input
  port(s): seat_d, back_h`、名前付きの後の位置引数
  `positional argument after a named argument in call to 'chair'`、
  組み込みへの使用 `builtin 'sin' has no input ports; ...`
- 名前付きreturn：未知ポート
  `compound 'pair' has no output port 'hih' (did you mean 'hi'?);
  output ports are lo, hi, mid`、重複
  `output port 'lo' of compound 'pair' is given twice in the return`、
  不足 `return of compound 'pair' is missing value(s) for output
  port(s): mid`、名前付きの後の位置値
  `positional return value after a named return value`

## 無いもの（書けないこと）

- 文字列型（形状名・由来パスは shape / path 値として受け渡しと
  比較だけができる。assertラベル・note キー／対象は
  リテラルのみ。文字列操作・文字列化・パスの連結・
  `shape[]` / `path[]` は無い）。
  整数は i32 のみ
  （i64・符号なし・ビット演算は無い）
- 配列の要素型は f32/i32/vec3/mat4/quat のみ（bool・instances・geometry・
  field・shape・path・配列の配列は無い）。for-each 構文、配列の等値比較、
  要素の部分更新（ミューテーション）も無い
- ミューテーション（再代入）、while ループ、再帰
  （状態遷移は fold で書く。履歴は配列状態の fold で貯める。
  フラクタルも fold の反復展開で書く、v0.61。著者定義の
  任意距離関数は書けない。マンデルバルブは
  `field_mandelbulb` プリミティブとしてのみ書ける、v1.07）
- geometry 型のブーリアン演算（場のCSG field_subtract 等では
  書ける）、頂点属性（頂点色・UV・保持法線。色は面ごとの
  材質スロット geometry_material で付ける、v0.38）、
  生の頂点列リテラル（プロファイル／パス点列と、fold の計算
  結果を渡す geometry_grid の位置列は書ける）
- 乱数（決定的評価）
- スキニングの高度な形：デュアルクォータニオンブレンド、
  疎な影響リスト、ボーン階層そのものの型（ボーン行列列は
  著者が合成する。geometry_skin は最小形、v0.31）
- else の無い if、早期 return の分岐（return は最後に1つが通常形）
- キーごとの接線・補間モード指定
  （モードは関数名の3択：線形／smoothstep／Catmull-Rom。
  クォータニオン型は v1.04、`quat[]` と `keyframe_quat` は
  v1.16 で入った）
