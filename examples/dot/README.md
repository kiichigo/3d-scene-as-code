# Dot（つむぎ）の制作実験

v1.44（`e71b946`）で制作した2作品。画像と動画を含む[制作レポート](report.html)はダウンロードしてブラウザで開けます。HTMLは当時の配置のまま保存しました。ここではシーンの import と制作メモの実行パスをリポジトリ内の配置に合わせています。

リポジトリ直下で LLVM を設定して実行します。

## [木製ベンチ](park_bench.scene) · [制作メモ](bench.md)

幅を変えても座面高や板間隔を保ち、脚とボルトが追従します。各幅で32件を検査します。

```sh
for w in 1.20 1.76 2.20; do
  python3 dcc.py run examples/dot/park_bench.scene --param width="$w" --summary
done
```

## [可動ライト](articulated-desk-lamp.scene) · [制作メモ](lamp.md)

4秒の往復を0.1秒ごとに評価し、ロッドと指定関節の接続、シェードの隙間、机上の光軸位置などを41姿勢×14件検査します。[制作時の測定値](metrics.json)は比較用です。サンプル間の無干渉や実際の照度は保証しません。

```sh
python3 dcc.py run examples/dot/articulated-desk-lamp.scene --frames 41 --dt 0.1 --values-only
```
