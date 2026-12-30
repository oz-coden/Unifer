# Unifer

Unifer は、不変な値とクラスによるカプセル化を組み合わせた静的型付き言語の設計案です。型とエフェクトを推論し、明示した制約をコンパイル時に検査することを目指します。

**試作段階** — 仕様の一部を実行できる Python 製のインタプリタを収録しています。実行前に一部の型を検査します。ネイティブコード生成は未実装です。

## サンプルを実行する

Python 3.10 以上を使用します。外部パッケージは不要です。リポジトリ直下で実行してください。Windows では python3 を py に置き換えられます。

```sh
python3 unifer.py examples/status.uf
python3 unifer.py --debug examples/effects.uf
```

最初のコマンドの出力は以下のとおりです。

```text
HP 10/10; OK
HP 5/10; LOW
HP 0/10; KO
Knight: LOW
値を埋め込む例は {hp}
```

[status.uf](examples/status.uf) の MAX_HP を 12 に変えると、最初の 3 行の HP は 12、6、0 になります。自作の .uf ファイルも同じ方法で指定できます。引数なしの main が開始点です。

| 対応状況 | サンプル |
|---|---|
| 出力を実行テストで確認 | status、numbers、effects、tuples、constraints、delivery、player、battle |
| 構文検査のみ | tasks |

[インタプリタ](unifer.py)は [EBNF](grammar/unifer.ebnf) から[共通パーサー](grammar/parser.py)が構築する構文木を評価します。整数と有理数、関数、範囲、foreach、タプル、文字列補間、契約の一部に対応します。実行テストは `python3 tests/test_interpreter.py` で確認できます。

- 通常の where を実行時に検査します。where debug は --debug 指定時のみ検査します。
- ジェネリクスや効果上限の静的な保証はありません。distinct type は構築条件を検査して基底値を使います。const は宣言の評価時に処理し、コンパイル時評価は保証しません。
- ジェネリッククラス、ジェネリック enum、非同期処理、オーバーロードなどは未対応です。対応するサンプルに現れる構文でも、すべての組み合わせを実装しているわけではありません。再帰深度や数値の大きさは実行環境の制限を受けます。

### プログラムを実行せずに検査する

```sh
python3 unifer.py --check examples/battle.uf
python3 -m unittest discover -s tests
```

[型検査](typecheck.py)は通常実行でも定数の初期化や main より前に行います。--check は検査だけで終了し、成功時は何も出力しません。診断にはファイル、行、列が付きます。変数の初期値、関数やメソッドの引数と戻り値、フィールド、条件、数値演算、タプルの添字など、型を特定できる範囲を検査します。呼ばれない関数や選択されない分岐も対象です。

初版は型が未確定な箇所の判定を保留します。特にジェネリック関数、部分適用・高階関数、固定長整数、配列長、効果の検査は不完全です。検査成功は実行可能性や型安全性全体の保証にはなりません。

### 騎士と魔獣の決闘

```sh
python3 unifer.py examples/player.uf
python3 unifer.py examples/battle.uf
```

[player.uf](examples/player.uf) はクロージャが保持する旧 HP の 100 と更新後の 70 を表示します。[battle.uf](examples/battle.uf) は同じ状態から行動を変えた場合の勝敗を比較します。出力は騎士、魔獣の順に 1 行ずつです。

| 状態 | 騎士の HP | 魔獣の HP |
|---|---:|---:|
| 2 回攻撃した分岐点 | 8 | 14 |
| 続けて攻撃 | 0 | 2 |
| 分岐点に戻って回復 | 17 | 14 |
| 回復後に 2 回攻撃 | 6 | 0 |
| 元の分岐点 | 8 | 14 |
| 2 本目の薬を使えず回復直後の状態を採用 | 17 | 14 |

[クラスの実行処理](objects.py)はプライマリコンストラクタ、単一継承、親の初期化、override と super、private と protected の実行時検査に対応します。with は更新全体をまとめて親子の不変条件を検査します。Self の具体型維持と事前・事後条件は実行時に確認します。

試作版では通常のコンストラクタは public の 1 個までで、本体は this.field への初期代入だけを扱います。親への引数は extends で指定します。コンストラクタのオーバーロード、型を省略した new、ブロック形式のラムダ、派生型の契約に関する静的な証明は未対応です。

### enum と match の実行範囲

`python3 unifer.py examples/delivery.uf` は pending と UF-42 を順に出力します。引数のないケースは値、データ付きケースは構築関数です。単純な束縛、破棄記号、ガード、既定の枝に対応し、選択した枝だけを評価します。ケース名はファイル内で一意にします。入れ子のパターンとリテラルによる分解は未対応です。

対象の列挙型を推論できる match では、main の前に分岐の網羅性を調べます。それ以外の match では対象値を評価した時点で検査します。ガード付きの枝だけでは、そのケース全体を処理したことにはなりません。

## 最小のプログラム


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
