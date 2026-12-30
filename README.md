# Unifer

Unifer は、不変な値とクラスによるカプセル化を組み合わせた静的型付き言語の設計案です。型とエフェクトを推論し、明示した制約をコンパイル時に検査することを目指します。

**設計段階** — このリポジトリには仕様草案と検討用のコード例を収録しています。コンパイラや実行環境はまだありません。

```text
rat mean(int a, int b) where {} = (a + b) / 2;

void main() {
    println(mean(1, 2) === 1.5);
}
```

整数の除算と十進小数リテラルはどちらも正確な有理数です。上の比較は型も値も一致するため、期待する出力は `true` です。画面への出力は main が担当します。

## 構文の検証

Python 3.10 以上で `python3 tests/check_grammar.py` を実行すると、[EBNF 草案](grammar/unifer.ebnf)から直接サンプルと境界例を検査できます。追加パッケージは不要です。[表記と検査範囲](docs/grammar.md)も参照してください。

## 設計を読む

- [言語仕様草案](docs/language.md) — 構文、型、値の更新、失敗、並列実行
- [where による制約](docs/where.md) — 値の検査と関数の契約
- [構築・効果・列挙型](docs/forms.md) — 部分適用と網羅的な分岐
- [設計判断録](docs/decisions.md) — 32項目の判断と未確定の境界
- [判定例](tests/cases.md) — 処理系が受理・拒否すべき例と期待結果

## サンプル

| ファイル | 読みどころ |
|---|---|
| [status.uf](examples/status.uf) | ドキュメントコメント・文字列補間・整数範囲・名前付き引数・定数 |
| [numbers.uf](examples/numbers.uf) | 正確な有理数とユークリッド除法 |
| [tuples.uf](examples/tuples.uf) | 複数戻り値・名前付きタプル・分解 |
| [constraints.uf](examples/constraints.uf) | 範囲の検査・非ゼロ整数・失敗の捕捉 |
| [player.uf](examples/player.uf) | 条件を維持した更新と旧状態の保持 |
| [battle.uf](examples/battle.uf) | 騎士と魔獣の決闘・継承・同じ状態からの分岐（[判定例](tests/cases.md)） |
| [effects.uf](examples/effects.uf) | 関数値、部分適用、失敗の捕捉 |
| [delivery.uf](examples/delivery.uf) | データ付き列挙型と網羅的な分岐 |
| [tasks.uf](examples/tasks.uf) | 非同期処理とホストの提供能力 |

各ファイルは独立したプログラムです。標準ライブラリの名前や非同期構文には暫定表記を含みます。
