# 中間表現と最適化

[処理系の構成](architecture.md) では、解析結果を保持する範囲、型付き中間表現の検証、ターゲットの選択、名前付きタプルとコールバックの変換規則を説明します。

## 命令列の読み方

`python3 unifer.py --emit-ir examples/generics.uf` で検査結果を表示します。定数の評価など通常の検査を行いますが、main は呼び出しません。次の関数を例にとります。

```unifer
int multiply(int factor, int x) = factor * x;
```

関数名とソース位置を示す見出しの下に、式を計算する命令が並びます。

```text
  000  %0: int = load factor
  001  %1: int = load x
  002  %2: int = binary * %0 %1
  003  result %2
```

左端の番号は命令の位置です。`%0` などは一回の式評価に使うレジスタで、隣の `int` は型検査器が決めた型です。`result` は呼び出し元へ式の値を返します。関数の return や事後条件の検査は外側の処理系が担当します。

| 命令 | 動作 |
|---|---|
| literal / load / global | リテラル、環境内の値、型引数を明示した関数や列挙型のケースを取得する |
| const | 最適化で事前に計算できた整数または真偽値を取得する |
| unary / binary | 単項・二項演算を実行する。精度や失敗の扱いは構文木の評価器と共通 |
| operator / select | 多重定義された演算子を呼ぶ、または選択済みの関数を値として取り出す |
| text / display / join | 文字列補間のテキストを復元し、式の値を表示用に変換して順に連結する |
| try / spawn / await | 子の命令列で発生した失敗を Result に包む、タスクを開始する、完了を待つ |
| hole / spread | 部分適用の空き引数を作る、または展開する配列やタプルを検査する |
| coerce | 指定された型に数値や複合値を変換する |
| array / tuple / index | 配列やタプルを作る、または要素を読み出す |
| call | 解決済みの呼び出し位置と引数名を使って実行する。組み込みメソッドや拡張メソッドにも使う |
| closure | ラムダの引数と本体を保持し、現在の環境を取り込む |
| constructor / construct | コンストラクタを取得する、引数がそろったクラスのコンストラクタを呼ぶ |
| super / member / with | 親クラスからの検索を指定する、メンバーを参照する、更新した値を作る |
| construct_with / with_chain | 構築と更新、または複数の更新をまとめて処理する |
| match | 対象を一度だけ評価し、パターンとガードを順に調べて選択した式を評価する |
| copy | 選択された分岐の値を合流先で使うレジスタに格納する |
| if_false / if_true / jump | 指定された命令番号へ条件付き、または無条件に移動する |
| ast | 対象の操作を従来の構文木評価器に渡す |
| result | 式の値を返す |

`if_false 7 %1` は、%1 が false なら命令 7 に進みます。`&&`、`||`、三項演算子では不要な側の計算を飛ばします。`a < f() <= b` では f() の結果を一度だけ取得し、最初の比較が真のときに限って b を評価します。

## 実行範囲と検証

型検査と効果検査の後に、式ごとの命令列を構築します。実行前に、命令の引数の個数、分岐先、条件レジスタの型、すべての到達経路で読み出し前に値が設定されていることなどを検査します。分岐は式内の前方に限ります。

ブロックの命令列は、各文から検査済みの式や入れ子のブロックを参照します。`foreach` では反復ごとに独立した環境を作り、内側からの `return` は関数の呼び出し元まで伝わります。`let` は単純なローカル変数の初期化を表す内部命令です。単純なクラス型の宣言も最適化時には `let` を使えます。分解、条件検査などが必要な宣言は `bind` で既存の束縛処理を使います。

メソッドチェーンはレシーバーを一度評価し、`member` で呼び出し先を取得してから引数を左から評価します。たとえば `xs.map(f).fold(0, add)` は、map の戻り値を次の fold のレシーバーにします。`try` は対象を別の命令列として保持し、その評価を始める前に失敗を捕捉できる状態にします。

コンストラクタ内部の初期化や契約検査は既存の処理系と共通です。委譲先を指定する `this(...)` では引数の式を命令列に変換し、委譲自体は初期化処理が担当します。単一の型を確定できないレジスタは `?` と表示します。命令に変換できない操作には `ast` を使い、その内側の式には独立した命令列を使えます。呼び出し先などは処理系内の構文情報を参照するため、命令一覧を独立したバイトコードとして配布することはできません。

## 最適化の前後を比較する

```sh
python3 unifer.py --emit-ir --no-opt examples/status.uf
python3 unifer.py --emit-ir examples/status.uf
```

`MAX_HP` の初期化式 `5 * 2` は、最適化前は2つのリテラルと乗算、最適化後は `const 10` になります。通常の実行でも最適化は既定で有効です。`--no-opt` で最適化前の命令列を実行できます。

1. 整数の加減乗算、ユークリッド除法と剰余、比較を定数畳み込みの対象とします。入力リテラルは64桁以内、計算結果は256ビット以内に制限します。これはコンパイル中の作業量を抑えるための上限で、言語の整数型の上限ではありません。
2. 分岐条件が確定した場合は到達しない命令を除きます。合流点では一方の経路でのみ成立する定数情報を引き継ぎません。
3. 連続する更新の中間値が一度しか使われない場合、下記の条件で命令をまとめます。
4. 各分岐先で必要なレジスタを後ろから調べ、不要になった安全な定数命令だけを削除します。命令番号とレジスタ番号を振り直し、検証を再実行します。

ゼロ除算、大きなべき乗、精度に依存する演算、関数呼び出しは事前計算しません。実行時に選ばれない枝も、型と効果の検査対象です。

## 更新に使う一時領域の所有権

```unifer
class Point(public int x, public int y) {}

void main() {
    auto p = new Point(0, 1).with(x: 2);
    auto q = p.with(x: 3).with(y: 4).with(x: 5);
    println($"{p.x},{p.y} / {q.x},{q.y}"); 2,1 / 5,4
}
```

- `construct_with` は、コンストラクタが初期化した未公開のフィールド領域に更新を適用します。上の例では p の生成に使います。
- `with_chain` は、元の値のフィールドを一度だけ浅くコピーし、そのコピーに順番に更新を適用します。q の計算中に p は変更されません。フィールドに入っている他のオブジェクトも変更しません。

この2つの命令にまとめる対象は、同じ式の中で隣接した命令です。中間レジスタの定義と読み出しが各一度で、途中に別の経路から入る分岐がないことを確認します。変数に保存した値や関数の戻り値については、別途、以下の解析を行います。

実行時のクラスにフィールドやクラスの条件がある場合は、継承した条件も含め、構築直後と各更新後に通常の検査を行います。途中の失敗を後続の更新で打ち消すことはできません。命令をまとめた場合も、更新式の評価順と評価回数は変わりません。

## ローカル変数と関数をまたぐ更新

```unifer
class Point(public int x, public int y) {}

Point make(int n) = new Point(n, 2);
Point move(Point p, int dx) = p.with(x: p.x + dx);

void main() {
    Point a = make(1);
    auto b = a.with(x: a.x + 1);
    auto c = move(b, 5);
    println(c.x); 7
}
```

`--emit-ir` のブロック欄に再利用の候補が表示されます。

| 表示 | 判定 |
|---|---|
| `fresh via make` | make が新しく構築した値の領域を追跡する |
| `reuse a` | a の領域を b の更新に引き継げる |
| `reuse b via move` | move に渡す b の領域を、関数内の更新に引き継げる |

上の例では a、b、c の計算に使う Point インスタンスの生成は最適化前の3回から1回に減ります。更新に使う式をすべて評価してからフィールドを書き換えるため、`p.with(x: p.y, y: p.x)` で座標を交換できます。

[所有権解析](../ownership.py)はブロックごとに新しい値の生成元と参照先を調べます。領域を引き継げるのは、生成後に元の変数を使う文が1つだけで、更新以外にその値を残さないことが分かる場合です。読み出しや分岐を含む複雑な式では、判定できなければコピーを使います。

- `auto old = a;` で別名を残す場合や、配列、ラムダ、ローカル関数、メソッド参照などに元の値が残る場合は引き継ぎません。
- `a.with(x: 9).with(y: a.x)` の後半で読む `a.x` は更新前の値です。最初の更新で a の領域を書き換えることはできません。
- 関数をまたぐ解析は、式形式または単一の return 文を持つトップレベル関数の直接呼び出しが対象です。入力の領域を引き継ぐのは第1引数を直接更新する場合です。多重定義、ジェネリクス、デフォルト引数、事前・事後条件、部分適用、名前付き引数、スプレッドを含む呼び出しには適用しません。
- 変数名が同じでも、呼び出しやループの反復ごとに領域の追跡は独立しています。実行時にも関数の宣言と値の一致を確認します。クラスに継承元を含む条件があれば、通常のコピーと検査を行います。

`--engine ast` で従来の評価器を指定できます。ファイル実行と REPL の両方に対応します。動作の比較にはリポジトリ直下で `python3 -m unittest discover -s tests -p test_ir.py` を実行してください。

## コレクションの更新

```unifer
int twice(int x) = x * 2;
bool keep(int x) = x > 4;

void main() {
    auto a = [1, 2, 3];
    auto b = [...a, 4];
    auto c = b.map(twice);
    auto d = c.filter(keep);
    println(d); [6, 8]
}
```

この例では、先頭のスプレッドが a の要素を引き継ぎ、map は同じ配列の各位置を更新します。filter は残す要素を前から順に詰め、最後に末尾を切り詰めます。コールバックの順序と呼び出し回数は変わりません。数値変換などで別の配列が必要な場合は新しい領域を使います。

Map の put、Set の add と集合演算、両方の remove では、ハッシュと挿入順の木にある各節点に所有者を示す印を付けます。同じ更新列に属する節点だけを書き換え、共有節点は変更する経路だけをコピーします。重複追加や存在しないキーの削除で元の値がそのまま返る場合にも、以前から共有されていた節点の所有権は移りません。

`--emit-ir` の `reuse` は文をまたぐ再利用の候補、`[edit]` は一つの式の中で連続して更新する候補です。別名、クロージャによる環境の取り込み、分岐や複数回の読み出しなどで一意性が不明なときは、元の値を保持します。再利用は割り当ての削減を目的としたもので、配列の拡張や木への新規挿入に伴う領域確保は発生します。

## C99 を直接生成する

```sh
python3 unifer.py --run-native examples/arrays.uf
python3 unifer.py --emit-c examples/battle.uf > battle.c
cc -std=c99 -O2 -Wall -Wextra battle.c -lgmp -o battle
./battle
```

C99 コンパイラと GMP の開発用ヘッダー、リンク用のライブラリが必要です。`--run-native` は PATH の cc、gcc、clang の順で最初に見つかったものを使用します。信頼できるソースとツールチェーンで実行してください。実行コードを隔離する機能はありません。

[生成器](../native_c.py) は Web 向けと同じ型付き IR を検証し、main から直接または間接的に呼び出せる関数を出力します。動的ディスパッチでは候補をすべて含めます。共通 IR への変換と検証にはプログラム全体が通る必要があります。生成した C ファイルには[値の管理と演算](../native_runtime.h)も含まれます。Unifer の処理系はビルド時と実行時のどちらにも不要です。

### 対応範囲と制約

- int と rat の計算に GMP を使います。負の除数を含むユークリッド除法、整数指数の累乗、型を区別する比較に対応します。分数の表示は有限小数になる場合に十進表記を使います。
- String は長さ付きの UTF-8 バイト列です。添字、長さ、パディング、区間置換では Unicode コードポイントを数えます。書記素単位の編集は未対応です。lower と upper を使用すると、[変換器](../native_case.py) が Python の Unicode データから変換表を生成し、C ソースに埋め込みます。実行環境のロケールには依存しません。
- 配列とタプル、負の添字、分解、スプレッド、map、filter、fold、scan、partition、zip、sortedBy などを扱えます。sortedBy は安定な挿入ソートを使用するため、逆順の大きな入力では二次時間を要します。
- クラスの構築、継承、インターフェース、with、enum と match、具体化された総称関数、Option と Result の一部、契約と try に対応します。配列と整数範囲を foreach で走査できます。
- Map と Set は挿入順を保ち、既存キーの更新で位置は変わりません。更新では元の値を保つためにコンテナを複製します。繰り返し put する場合はコピーの負担が増えます。配列の groupBy と countBy は集計用の Map を内部で直接更新します。sumOf にも対応します。
- 整数範囲では step と reversed を組み合わせられます。長さと総和は配列を作らず、多倍長整数で求めます。
- [テキスト入出力](../native_files.h)では readText と writeText が Result を返します。許可のないアクセスは PermissionDenied です。実行時の `--allow-read PATH` と `--allow-write PATH` は操作ごとにファイルの末尾の名前を登録します。同じ操作で同名の登録はできません。パスは生成コードに埋め込みません。
- ファイルの許可には POSIX の O_NOFOLLOW が必要です。信頼できる親ディレクトリを指定してください。最終要素のシンボリックリンクはたどりません。UTF-8 の通常ファイルを 4 MiB まで読み書きでき、入力先頭の BOM は除きます。出力は排他的に新規作成します。作成後の書き込みに失敗すると部分的なファイルが残ることがあります。
- real、f32、f64 の演算、JSON、非同期タスク、npm、一般の遅延列や並列処理は対象外です。実行時に別処理系へ切り替える機構はありません。
- 値は参照カウントで共有します。関数の引数は借用し、返り値の参照を呼び出し側へ渡します。with と配列更新では変更先のコンテナを複製します。戻り時や失敗時には関数のレジスタを解放します。`-DUNIFER_CHECK_VALUES` を指定すると main の終了後に未解放の値がないか検査します。この検査は GMP 内部のメモリを追跡しません。
- 末尾の直接自己呼び出しは引数を一時領域に退避してから反復します。それ以外の呼び出しは深さ 512 が上限です。メモリ不足や深さの上限超過は処理を終了します。

`--emit-ir-json` と `ir_c.py` は、次節のスカラー形式専用の独立した変換経路です。

## スカラー IR と C99 への変換

`--emit-ir-json` は main を実行せず、型検査と通常の IR 構築後に [scalar_ir.py](../scalar_ir.py) で変換した JSON を標準出力へ書きます。`--no-opt` と併用できます。テキストの `--emit-ir` は処理系内部の情報を含む確認用の表示です。

```sh
python3 unifer.py --emit-ir-json examples/scalar.uf > scalar.json
python3 ir_c.py scalar.json > scalar.c
cc -std=c99 -O2 scalar.c -lgmp -o scalar
./scalar
```

[ir_c.py](../ir_c.py) は Python 標準ライブラリだけを使用します。JSON とこのファイルを別のディレクトリに移しても C を生成できます。C のコンパイルには GMP のヘッダとライブラリが必要です。動的リンクした実行ファイルの配布先にも対応する GMP 共有ライブラリが必要です。

### 対応範囲

- int と bool の引数、ローカル変数、戻り値、void 関数、引数なしの void main。直接呼び出しと再帰、loop、println、三項演算子、短絡評価、連鎖比較に対応します。
- 整数の符号、加減乗算、ユークリッド除法と剰余、比較、真偽値の否定と等価比較に対応します。整数は GMP の多倍長表現を使い、負の除数でも余りを非負に保ちます。
- 分数を返す除算、実数、文字列、クラス、コレクション、高階関数、契約、汎用型、foreach、try などを含む命令列は出力できません。型や命令が未対応の場合は変換をエラーで終了します。
- 呼び出し引数は最大128個、main からの呼び出しの深さは最大512です。直接の末尾再帰で再利用するフレームは深さに加算しません。ゼロ除算と深さの超過は実行時に標準エラーへ報告して異常終了します。現段階ではソース位置を含む実行時診断や例外捕捉には対応していません。

### 反復への変換

loop は条件判定、終了先への前方分岐、本体、状態の同時更新、条件判定への `loop_back` で表します。後方移動先で初期化済みと見なすレジスタは、戻る時点でもすべて初期化されている必要があります。Web 変換ではループ中に遅延評価の参照が残る場合に制限があります。

自己呼び出しからコピーと無条件の前方分岐だけを経て同じ結果を返す場合、C99 と Web の生成器は次の引数を確定してから関数先頭へ戻ります。C99 では一時レジスタを経由して GMP の値を交換します。事後条件の検査など、呼び出し後に処理が残る場合は通常の呼び出しを使います。

### JSON 形式

形式識別子 `format` は `unifer.scalar/1` です。`entry` が `functions` 配列中の開始関数を指します。各関数の `types` はレジスタ型の配列で、先頭の `params` 個を引数に使用します。`returns` は戻り値の型、`code` は命令の配列です。関数番号、レジスタ番号、命令番号はすべて0始まりです。

| 命令の例 | 意味 |
|---|---|
| `["const", 1, "42"]` | レジスタ1に整数42を設定。整数は10進文字列、真偽値は "0" または "1" |
| `["+", 2, 0, 1]` | レジスタ0と1の和をレジスタ2へ格納 |
| `["loop_back", 2]` | 反復のため、現在位置より前の命令2へ移動 |
| `["if_false", 8, 3]` | レジスタ3が偽なら命令8へ移動 |
| `["call", 4, 1, 2]` | レジスタ2を引数に関数1を呼び、結果をレジスタ4へ格納 |
| `["print", 4]` | レジスタ4を改行付きで出力 |
| `["return", null]` | void 関数から戻る。値を返す場合は null の位置にレジスタ番号を指定 |

出力時と C への変換時に、形式、命令、型、呼び出し先、前方分岐と反復先、全経路でのレジスタ初期化を検査します。生成する C の識別子は数値から構築します。検査はプログラムの実行時間や消費メモリの上限を保証しません。

## Web 向けの変換

以下は main のあるプログラムの変換手順です。unifer.json で library を指定した入口の --emit-ts と --emit-js は、選択した関数を直接エクスポートします。この場合は [npm ライブラリの作成](packages.md#npm-ライブラリの作成)を参照してください。

[ir_ts.py](../ir_ts.py) はスカラー IR と Web IR の両方を読み込み、ES2020 向けの TypeScript または JavaScript のモジュールを生成します。変換には Python 標準ライブラリだけを使用し、main は実行しません。

```sh
python3 unifer.py --emit-ts examples/web.uf > web.ts
python3 unifer.py --emit-js examples/web.uf > web.mjs
python3 unifer.py --emit-html examples/web.uf > web.html
```

TypeScript コンパイラがあれば `tsc --strict --target ES2020 --module ES2020 web.ts` で web.js を生成できます。web.mjs は直接読み込めます。次の例を同じディレクトリに test.mjs として保存し、`node test.mjs` で実行します。

```js
import { createProgram, run } from "./web.mjs";

const program = createProgram();
console.log(program.damage(100n, 27n));  // 73n
console.log(program.enabled(true, 73n)); // true
console.log(program.quotient(-12n, -5n));  // 3n
console.log(program.remainder(-12n, -5n)); // 3n
run(line => console.log(line));
```

- インポート時に main は実行されません。`run(write)` は main を呼び、`createProgram(write)` は型引数のない、オーバーロードしていないトップレベル関数を元の名前で呼び出せるオブジェクトを返します。write は println の出力を改行なしで1行ずつ受け取ります。省略時は console.log に送ります。
- int は bigint、bool は boolean です。引数の数と型を検査し、number を渡すと TypeError が発生します。ゼロ除算は DivisionByZero、深さ512を超える呼び出しは CallDepthExceeded で停止します。
- JSON から直接生成する場合は `python3 ir_ts.py scalar.json --target js > scalar.mjs` を使います。指定できる出力形式は ts（既定）、js、html です。同じディレクトリに検証用の ir_c.py を置きます。Web IR には web_ops.py、web_runtime.py、web_numeric.py、web_std.py、standard_values.py、npm_bridge.py、npm_lodash.json、npm_validator.json も必要です。HTML 出力には web_demo.html も必要です。JSON だけから生成した場合、元のソースと引数名は表示できません。

### Web の数値と関数呼び出し

```sh
python3 unifer.py --emit-js examples/web/scoreboard.uf > scoreboard.mjs
```

```js
import {createProgram, formatValue, makeNumber} from "./scoreboard.mjs";

const game = createProgram();
console.log(game.report(36n, 24n));                    // Black wins by 12
console.log(formatValue(game.blackShare(1n, 2n)));      // 1/3
console.log(formatValue(game.percent(makeNumber("rat", 1n, 8n)))); // 12.5
```

- `int(text)` は前後の空白、符号、Unicode の十進数字、数字間のアンダースコアを受け付けます。`text.toIntOrNone()` は前後の空白を除いた後に符号と ASCII 数字を検査し、形式が合わなければ None を返します。
- `toJson` で有理数を数値として書き出すには有限小数で表せる必要があります。たとえば 1/3 は `NonTerminatingDecimal` になります。
- int は bigint です。rat、real、f32、f64 は型を保持した不変値です。JavaScript から渡す値は同じ生成モジュールの makeNumber に型名、分子、必要なら分母を指定して作ります。分母を省略すると 1 になります。通常の number やフィールドを模倣したオブジェクトは公開関数の引数検査で拒否されます。
- 算術演算は分子と分母を多倍長整数で処理します。rat は約分し、real は指定された十進精度（既定 34 桁）、f32 と f64 は各形式の有効桁数で丸めます。等距離なら偶数側を採用します。数値同士の == は値、=== は型と値を比較します。pi は変換時の精度で埋め込み、sqrt と approxEqual は生成先で評価します。
- Web の数値対応はスカラー中心です。実数の配列、任意の数値型と標準ライブラリの全組み合わせには対応していません。極端な指数、負のゼロ、指数表示の末尾のゼロについて、インタプリタと同じ表現は保証しません。大きなべき乗には実行環境のメモリと BigInt の上限が適用されます。
- Unifer の呼び出しでは型検査で選ばれたオーバーロードを使い、明示された引数を記述順に一度ずつ評価します。省略された引数の既定値は宣言順に評価します。JavaScript の公開関数は全引数を位置順に取ります。オーバーロードや既定値を JavaScript から使う場合は、呼び出しを包む一意な名前の関数を定義してください。
- 対応する型の範囲で、型を文脈で決める new、透過的な型エイリアス、スカラー定数、int を基底とする distinct type、固定長が分かる配列の引数展開を使えます。ローカル関数やブロック形式のラムダは捕捉した値を内部関数の引数に変換します。再帰するローカル関数、ジェネリックなローカル関数、ローカル関数の既定引数や契約には制限があります。
- 独自 enum の値は各ケースのフィールド型を保持します。ガードのない match でフィールドを取り出せます。JavaScript からは生成モジュール内の関数が返した値を渡します。ケース名が同じ構造のオブジェクトを渡しても型検査は通りません。

### Web の標準値とホスト機能

- [線形代数と統計](../examples/linear_stats.uf)では `Array<rat>` とその二次元配列を使用します。整数配列から変換した値も分子と分母を保持します。average は空なら None を返します。round の中間値は偶数側に丸めます。
- [標準操作の例](../examples/library.uf)の `new Random(seed)` はインタプリタと同じ SplitMix64 を使います。nextInt、shuffle、choice は結果と次の状態の組を返します。
- [日時・パスの例](../examples/toolkit.uf)の Date、Time、DateTime は UTC の暦と秒単位の演算を使用します。Path は POSIX 形式の文字列を操作します。matches、findAll、replaceRegex は JavaScript の Unicode 正規表現を使用するため、文字クラスや名前付きグループなどは Python と挙動が異なる場合があります。置換後の文字列はリテラルです。
- 生成モジュールの `run(write, host)` と `createProgram(write, host)` は、第 2 引数でホスト機能を受け取ります。省略時はファイル操作に Err("PermissionDenied") を返し、通信タスクは待機時に PermissionDenied で失敗します。HTML にローカルのファイルや応答データは埋め込まれません。

```sh
python3 unifer.py --emit-js examples/wordcount.uf > wordcount.mjs
python3 unifer.py --emit-js examples/tasks.uf > tasks.mjs
python3 unifer.py --run-js --responses examples/responses.json examples/tasks.uf
```

次のコードを同じディレクトリの `demo.mjs` に保存して `node demo.mjs` で実行できます。

```js
import {run as count} from "./wordcount.mjs";
import {run as request} from "./tasks.mjs";

const files = new Map([["words.txt", "A a\n猫"]]);
count(console.log, {
  readText(name) { return files.get(name); },
  writeText(name, text) { files.set(name, text); }
});
console.log(files.get("counts.txt"));

await request(console.log, {
  async fetchText(url) {
    if (url !== "https://example.org/message") throw new Error("Unknown URL");
    return "Hello from Unifer!";
  }
});
```

readText と writeText は同期関数です。読み込みは文字列を返し、書き込みは失敗時に例外を投げます。上限は UTF-8 で 4 MiB です。ホスト側でアクセス先や上書きの可否を制限してください。`--run-js` は応答ファイルを使用でき、実ファイルの許可や HTTPS の許可はインタプリタ実行専用です。

fetchText は文字列またはその Promise を受け取る遅延タスクを作ります。spawn または最初の await で一度だけ開始し、ホストの失敗は NetworkError になります。Web では未待機のタスクの終了や失敗の検査を行わないため、結果を必要とするタスクには必ず await を使用してください。

### 遅延列と並列処理

```sh
python3 unifer.py --emit-js examples/web_pipeline.uf > pipeline.mjs
python3 unifer.py --emit-html examples/web_pipeline.uf > pipeline.html
```

```js
import { createProgram } from "./pipeline.mjs";

const u = createProgram();
u.fibonacci(6n);                         // [0n, 1n, 1n, 2n, 3n, 5n]
u.cachedSquares([3n, 5n, 3n]);           // [9n, 25n, 9n]
await u.oddSquares([7n, 2n, 3n, -5n]);   // [49n, 9n, 25n]
```

- generate と unfold は Stream を生成します。lazy と take の結果は有限の Sequence です。列は不透明な値として同じモジュールの関数に渡せます。HTML では引数の型に合う生成関数を選べます。形だけを合わせたオブジェクトは拒否します。
- memo.new は引数の個数と対象関数を記録した内部キャッシュを作ります。memo.call では呼び出し先と引数の型を検査します。キャッシュは生成したモジュールの内部でだけ使用できます。
- parallelMap と parallelFilter を含む関数とその呼び出し元は非同期になります。main が非同期の場合は run の完了も await で待ちます。[対応する型と Worker の使用条件](lazy.md#web-での実行)を参照してください。

### 文字列と配列

```sh
python3 unifer.py --emit-web-ir-json examples/web_text.uf > words.json
python3 ir_ts.py words.json --target js > words.mjs
```

```js
import { createProgram } from "./words.mjs";

const u = createProgram();
u.words("Hello   UNIFER\n猫");   // ["hello", "unifer", "猫"]
u.tags(["猫", "犬"], "#");       // ["#猫", "#犬"]
u.sum([4n, 3n, -2n, 6n]);       // 11n
u.last("猫🐾");                  // "🐾"
```

| Unifer | TypeScript | 呼び出し規約 |
|---|---|---|
| String | string | 添字と長さは Unicode コードポイント単位 |
| Array<int> | readonly bigint[] | 整数要素には bigint が必要 |
| Array<bool> | readonly boolean[] | 真偽値だけを受け取る |
| Array<String> | readonly string[] | 文字列だけを受け取る |

公開関数は配列引数をコピーし、各要素の型を検査します。戻り値の配列は内側の配列まで Object.freeze で変更を禁止します。戻り値の Map と Set はコピーなので、JavaScript で変更してもクラス内部には影響しません。負の添字は末尾から数え、範囲外の添字や不正な substring の区間は IndexOutOfBounds になります。配列の等価比較は要素ごとに行います。

- 文字列は連結、補間、String.format、length、isEmpty、trim、lower、upper、lines、chars、split、replace、replaceFirst、replaceRange、padStart、padEnd、repeat、substring、contains、startsWith、endsWith、indexOf と文字列配列の join に対応します。結合文字や絵文字の並びが複数のコードポイントになることがあります。大小文字変換には実行環境の Unicode データを使います。
- [入力と配列の例](../examples/web_inputs.uf)では Option の map、flatMap、filter、isSome、isNone、orElse と toIntOrNone を使えます。Web IR では型が確定した Option のコールバックを検査し、Some のときだけ実行します。
- 基本要素型の配列には get、first、last、zip、unzip、chunked、windowed を使えます。toString と整数の gcd、lcm、factorial、floor、ceil、round にも対応します。Random、有理数変換、average、print、readLine、readInt はインタプリタで使用してください。
- [配列の基本操作](values.md#配列の基本操作)は Web IR で `array.updatedAll` などの命令になります。分岐の結果の要素型が確定していれば、空の配列リテラル `[]` もその型で変換します。
- 配列はリテラル、リテラル内の展開、添字、in、map、mapIndexed、flatMap、filter、fold、scan、any、all、count、takeWhile、dropWhile に対応します。コールバックには名前付き関数と式形式のラムダを使用できます。
- [並べ替え、重複除去、集計](values.md#並べ替え重複除去集計)に対応します。Web の数値集計は int を基本とし、sum、product、average は有理数の配列にも対応します。Map のキー、groupBy の要素とキーは int、bool、String が対象です。Map の値と Option の中身にはこれらの型の配列も使えます。グループ一覧などの2次元配列は `Array<Array<int>>`、`Array<Array<bool>>`、`Array<Array<String>>` に対応します。
- Range の JavaScript 表現は `{start, stop, step}` です。各値は bigint で、stop は範囲に含まず、step は 0 以外です。生成 HTML の入力欄では Unifer の範囲式に合わせ、終点を含む `[始点, 終点, 歩幅]` を指定します。
- クラスの配列、入れ子のクラス配列、Option に入ったインスタンスは、モジュールが保持する型情報を使って検査します。たとえば `Array<Box<int>>` には同じモジュールが生成した該当型の値を渡してください。同じフィールドを持つ JavaScript のオブジェクトは拒否されます。
- foreach は基本型の配列、Range、有限の Sequence で使えます。Web では本体に単純な束縛、式文、値の破棄を記述できます。
- 公開関数の固定長配列引数は Web 変換の対象外です。トップレベルの事前条件と事後条件は、変換可能な式ならクラス宣言がなくても検査します。

### Web での JSON と Result

[得点の例](../examples/web_scores.uf)で parseJson、toJson、Result の分岐を試せます。生成モジュールは JSON の整数を bigint として読み、整数と小数を区別します。重複キー、対応のないサロゲート、構文エラーは `Err(InvalidJson)` になります。Json は get、at、asArray、asString、asBool、asInt、isNull に対応します。小数部を持つ値を asInt で取得すると None を返します。asRat は対象外です。

Result はエラー型が String、組み込みの失敗型、その和型、Never の場合に対応します。成功型にはスカラー値、Json、基本型の配列、クラス、タプル、入れ子の Result などを使えます。isOk、isErr、map、flatMap、mapError、orElse に対応します。match は Ok と Err、失敗型、ガード、既定の枝を上から順に処理します。toJson は int、bool、String、Json、これらの一次元配列、基本型の二次元配列、Web で扱える文字列キーの Map が対象です。

`try expr` は検査済みの式を内部関数に変換し、成功した値を Ok、ゼロ除算、範囲外アクセス、制約違反などの Unifer の失敗を Err として返します。捕捉対象外の JavaScript の例外は呼び出し元に伝わります。

`attempt` 命令は出力レジスタ、内部関数番号、失敗型、キャプチャするレジスタを順に持ちます。失敗型のない旧形式は `Failure` として読み込みます。`result.failureIs` は Result レジスタの Err が指定した失敗型に属するかを判定します。これらの型付き命令を含む新しい出力には 0.53.0 以降の変換器が必要です。

[失敗型の例](../examples/effects/failures.uf)の `compute` は TypeScript で `Result<bigint, "DivisionByZero" | "IndexOutOfBounds">` を返します。`Never` は `never` になります。具体的な型を指定した公開引数の Err に別の失敗名を渡すと、JavaScript からの呼び出しでも TypeError になります。


Web 向けの直接変換と `--emit-web-ir-json` は `unifer.web/1` を使用します。スカラー IR と命令の検証を共有し、Web 固有の型、メソッドの引数、コールバックの署名も検査します。functions の先頭 public 個が公開関数です。後続の関数にはラムダ本体を格納し、外側のスコープから参照する値を通常の引数に続けて渡します。C99 向けには従来どおり `--emit-ir-json` で `unifer.scalar/1` を生成してください。

### Map、Set、Option、タプル

[単語集計の例](../examples/web_counts.uf)は、文字列の分割、Map への集計、初出順での表示を組み合わせています。半角空白、タブ、改行を区切りとし、英字を小文字に揃えます。日本語の形態素解析は行いません。

```sh
python3 unifer.py --emit-js examples/web_counts.uf > counts.mjs
python3 unifer.py --emit-html examples/web_counts.uf > counts.html
```

```js
import { createProgram } from "./counts.mjs";

const u = createProgram();
const text = "Red blue red";
u.counts(text);          // Map { "red" => 2n, "blue" => 1n }
u.unique(text);          // Set { "red", "blue" }
u.lookup(text, "RED");   // { tag: "Some", value: 2n }
u.lookup(text, "green"); // { tag: "None" }
u.heading(u.summary(text)); // "3 words / 2 unique"
```

| Unifer | TypeScript での表現 | HTML の引数欄の例 |
|---|---|---|
| Map<String, int> | `ReadonlyMap<string, bigint>` | `[["red", 2], ["blue", 1]]` |
| Set<String> | `ReadonlySet<string>` | `["red", "blue"]` |
| Set<rat> | `ReadonlySet<rat>` | `["1/2", "2/4", 2]` |
| Option<int> | `{tag: "Some", value: bigint}` または `{tag: "None"}` | `0` または `null` |
| (int total, int kinds) | `readonly [bigint, bigint]` | `[3, 2]` |

HTML の複合型の入力で JavaScript の安全な整数範囲を超える値は、`[["red", "9007199254740993"]]` のように整数を引用符で囲んでください。Option<String> の場合、JSON の `"null"` は文字列を格納した Some、`null` は None を表します。

- Map のキーと Set の要素は int、bool、String に対応します。Set では rat も使用できます。有理数は約分した値で区別するため、上の例の要素数は 2 です。Map の値と Option の要素はこれらの型とその配列を扱えます。Option はこれらを組み合わせた平坦なタプルも扱えます。Map は put、get、keys、values、entries、Set は add、toArray、union、intersection、difference を備えます。両者で size、isEmpty、contains、remove、in が使えます。
- 反復と表示は挿入順です。既存のキーを更新すると位置は変わらず、削除してから追加すると末尾に移ります。等価比較では挿入順を無視します。
- 公開関数は受け取った Map と Set をコピーします。更新でも新しいコレクションを作るため、既存の値は変化しません。JavaScript 側では Map と Set の API を使えます。読み取り専用の制約は TypeScript 上のものです。有理数の集合は Set を継承し、has、add、delete にも値による比較を適用します。更新ごとにコピーするため、大量の異なるキーを順に追加する処理では総コピー量が二次的に増えます。
- Option は Some、None、orElse と、ガードのない Some と None の2分岐の match に対応します。配列の find は Option を、partition は条件に合う配列と残りの配列のタプルを返します。
- タプルのフィールドには int、bool、String、rat などを指定できます。タプルの配列や入れ子のタプルも使用できます。生成コードでは位置でアクセスし、等価比較にはフィールド名とその順序も使います。負の添字と、不要な値を `_` で捨てる分解を利用できます。

### クラスとインターフェース

[騎士と斥候の例](../examples/web_knight.uf)では、Fighter を継承した Knight と Scout に同じ攻撃を与えます。Knight は親の incoming を呼び出してから防御力を引きます。Scout は親の処理をそのまま使います。

```sh
python3 unifer.py --emit-js examples/web_knight.uf > knight.mjs
python3 unifer.py --emit-html examples/web_knight.uf > knight.html
```

```js
import { createProgram } from "./knight.mjs";

const u = createProgram();
const knight = u.knight(100n);
const scout = u.scout(100n);
u.remaining(knight, 12n);   // 92n
u.remaining(scout, 12n);    // 88n
u.title(knight);            // "[Knight]"
u.battle("Ada", 100n, 4n, 12n); // "[Ada] 100 → 84"
```

HTML の remaining では、player に渡すインスタンスを作る関数を選択します。候補は、戻り値が引数の宣言型に適合し、クラス型の引数を必要としないトップレベル関数です。たとえば Fighter に対しては knight と scout が候補になります。対応する関数がない場合は、クラスを生成するトップレベル関数を追加してから HTML を再生成してください。

- JavaScript には同じ生成モジュールが作った、フィールドを持たない凍結済みのオブジェクトを渡します。フィールドの値と具体クラス名はモジュール内の WeakMap に保持します。公開関数は値の出所と具体クラスを検査します。単に同じプロパティを持つオブジェクトや JSON に変換して復元した値は渡せません。
- インターフェースの既定実装、抽象メソッド、単一継承、override、super、Self を扱います。通常の呼び出しでは具体クラスの実装を選びます。super はメソッドを宣言したクラスの親から探索します。メソッドの名前付き引数と既定引数を扱えます。
- 主コンストラクタ、親への引数転送、フィールド初期値、明示的な this.field への代入と this(...) の委譲に対応します。with は元のインスタンスを保持し、構築時と各更新直後に継承した条件も検査します。
- 条件違反は InvariantViolation、PreconditionViolation、PostconditionViolation として報告します。メソッドは継承元の事前・事後条件も検査します。
- この変換では同一プログラムに含まれる具体クラスを列挙します。Web IR の classes に継承関係とフィールドの型を格納し、dispatch 命令ごとに実装の網羅性、引数、戻り値を検証します。外部 JavaScript からのクラス追加には対応していません。

### ジェネリクスのWeb変換

[web_boxes.uf](../examples/web_boxes.uf) は、読み出し専用の `Readable<T>` を実装する `Box<T>` と、値の型を変えられるメソッド `map<U>` の例です。

```sh
python3 unifer.py --emit-js examples/web_boxes.uf > boxes.mjs
python3 unifer.py --emit-ts examples/web_boxes.uf > boxes.ts
python3 unifer.py --emit-html examples/web_boxes.uf > boxes.html
```

```js
import { createProgram } from "./boxes.mjs";
const u = createProgram();
u.readInt(u.intBox(95n));       // 95n
u.readLabel(u.textBox("95"));   // "95"
u.upgrade(80n, 15n);            // "80 → 95"
u.badge(95n, "Score");          // "Score 95"
u.finalScore([42n, 75n, 95n]);  // 95n
```

`readInt` は `Readable<int>` を受け取ります。`u.readInt(u.textBox("95"))` は TypeScript の型検査で拒否され、JavaScript で実行すると TypeError になります。HTML の生成関数の候補も型引数を区別します。

- 変換時に型検査で確定した型引数を使います。`wrap(value)` のような推論と `wrap<String>(value)` のような明示指定に対応します。Web IR では `@Box<int>` と `@Box<String>` に別々のフィールド型と継承関係を記録します。継承の各段階で型変数を置き換え、到達可能な実装が揃ってから呼び出し先の網羅性を検査します。
- ジェネリック関数は必要な組み合わせごとに内部関数を生成します。引数の渡し方やコールバックが同じなら生成した関数を再利用し、ラムダが捕捉した値は毎回渡します。[generics.uf](../examples/generics.uf) の apply、twice、last と位置引数の部分適用も試せます。
- JavaScript や TypeScript に公開する入口は、型引数のない、オーバーロードしていないトップレベル関数です。たとえば `Box<int> intBox(int value) = wrap(value);` を定義すると、生成先から `intBox` を呼び出せます。生成後に任意の型で `wrap<T>` を呼び出すことはできません。
- 型引数と演算は Web IR が扱える範囲に限ります。`Box<Array<int>>` は扱えますが、任意の関数値を引数とする外部 API、再帰的なコンストラクタは対象外です。非ジェネリックなコンストラクタには位置引数での部分適用も使えます。

Web IR は検査済みのプログラムを移すための形式です。外部から入手した IR や生成コードは、実行前に内容を確認してください。

### npm 連携

[サンプル](../examples/npm/main.uf)は Lodash 4.18.1 と validator 13.15.35 を使用します。`import npm::lodash as ld;` と `import "npm:lodash" as ld;` は同じ意味です。別名を省略すると lodash になります。読み込みはファイル単位です。

```unifer
import npm::lodash as ld;
use ld.{uniq as unique, difference};

Array<String> missing(Array<String> want, Array<String> have) {
    return unique(difference(want, have));
}

void main() {
    println(missing(["red", "blue", "red"], ["blue"])); ['red']
}
```

`ld.uniq(xs)`、`ld::uniq(xs)`、`uniq(ld, xs)`、上記の `unique(xs)` は同じ呼び出しに解決されます。各関数は位置引数を取ります。配列の要素型は int、String、bool のいずれかです。配列を2つ渡す場合は要素型を揃えてください。表中の角括弧は省略できる引数を表します。

| 関数 | 引数 | 結果 |
| --- | --- | --- |
| uniq | xs | 最初の出現順に重複を除去 |
| sortedUniq | xs | 整列済み配列の隣り合う重複を除去 |
| reverse | xs | 順序を反転 |
| head、first、last | xs | 先頭または末尾の要素を Option で返す |
| nth | xs, [n] | n 番目の要素を Option で返す。既定値は 0、負数は末尾から数える |
| take、takeRight | xs, [n] | 先頭または末尾から n 個を取得。既定値は 1 |
| drop、dropRight | xs, [n] | 先頭または末尾から n 個を除去。既定値は 1 |
| slice | xs, [start], [end] | start 以上 end 未満の範囲を取得 |
| tail、initial | xs | 先頭または末尾を1つ除いた配列 |
| union | xs, ys | 両方を合わせ、重複を除去 |
| intersection | xs, ys | 両方にある要素を重複なく列挙 |
| difference | xs, ys | ys に含まれない xs の要素。xs 内の重複は保持 |
| xor | xs, ys | 片方にだけある要素を重複なく列挙 |

validator では以下の関数を使用できます。省略可能な設定オブジェクトや追加の引数は渡さず、ライブラリの既定値を使用します。

| 引数 | 戻り値 | 関数 |
| --- | --- | --- |
| String | bool | isAscii、isEmail、isEmpty、isHexColor、isInt、isJSON、isLowercase、isUUID、isUppercase |
| String, String | bool | equals |
| String | String | escape、unescape、trim、ltrim、rtrim |

型検査と Web IR の検証には [npm_lodash.json](../npm_lodash.json) と [npm_validator.json](../npm_validator.json) を使用します。関数の呼び出しには SideEffect に属する Npm エフェクトが付きます。純粋性を要求する `where {}` では使用できません。JavaScript に渡す配列はコピーします。戻り値の配列も要素を検査した後にコピーして凍結します。要素が int のときは bigint のまま扱います。

- TypeScript の戻り値が `T | undefined` の場合、undefined を None に、型の合う値を Some に変換します。0、false、空文字列も Some です。null は拒否します。
- 添字と個数に限り int を JavaScript の number に変換します。この引数を指定した呼び出しには Overflow も推論されます。安全な整数範囲（絶対値が 9,007,199,254,740,991 以下）を超えた場合は、外部関数を呼ぶ前に例外を送出します。

#### 宣言ファイルからの型生成

[bindings.js](../examples/npm/bindings.js) は TypeScript Compiler API を使い、参照先を含めて宣言を解析します。対象ライブラリの JavaScript は実行しません。リポジトリ直下で次のコマンドを実行します。

```sh
npm ci --prefix examples/npm --ignore-scripts
node examples/npm/bindings.test.js
node examples/npm/bindings.js --check npm_lodash.json
node examples/npm/bindings.js --check npm_validator.json
node examples/npm/bindings.js --bundled validator > candidate.json
```

引数なしでは @types/lodash を使用します。`--bundled` には lodash または validator を指定できます。公開する名前は明示的に選択しています。互換性のある宣言を解決できない場合や、対応可能なオーバーロードの変換結果が複数に分かれる場合は生成に失敗します。更新する場合は candidate.json と既存の型情報の差を確認してから差し替えてください。通常の型検査やエディタ補完は同梱データを参照します。

別のライブラリを調べる場合、たとえば次の内容を example.d.ts に保存します。

```typescript
export declare function uniq<T>(array: readonly T[]): T[];
export declare function element<T>(xs: T[], index?: number): T | undefined;
```

`node examples/npm/bindings.js --inspect example.d.ts` は宣言候補と対応できなかった関数の理由を JSON で出力します。上の例の宣言候補は次の3つです。

```unifer
Array<T> uniq<T>(Array<T> a0) where {Npm};
Option<T> element<T>(Array<T> a0) where {Npm};
Option<T> element<T>(Array<T> a0, int a1) where {Npm, Overflow};
```

候補は型を確認するための表示です。実行可能なトップレベル定義や自動インストールの指定にはなりません。総称関数では、型変数1つを共有する配列と省略可能な数値引数を取り、同型の配列または省略可能な要素を返す関数に対応します。配列の可変長引数は2配列に限定し、数値引数は整数として使用できるという仮定で表示します。任意の数値やコールバック、複雑な条件型には一般対応していません。Lodash の reverse には書き込み可能な配列の制約を扱う専用処理があります。候補の抽出だけでは実行可能な npm パッケージは増えません。

#### 追加パッケージの選択

`--package` の引数は npm パッケージ名、モジュールの宣言ファイル、公開する関数名の順です。複数の関数を指定できます。例では [package-lock.json](../examples/npm/package-lock.json) に固定した change-case 5.4.4 を使用します。ライブラリのバージョンと宣言ファイルが一致することを確認してください。

```sh
node examples/npm/bindings.js --package change-case examples/npm/node_modules/change-case/dist/index.d.ts camelCase kebabCase split > case.json
python3 unifer.py --npm-bindings case.json --check examples/npm/custom.uf
python3 unifer.py --npm-bindings case.json --run-js examples/npm/custom.uf
```

```unifer
import "npm:change-case" as words;
import npm::lodash;
import npm::validator as check;

String slug(String text) = words.kebabCase(check.trim(text));
Array<String> keywords(String text) = lodash.uniq(words.split(text));
```

この例では生成済みの [change-case.json](../examples/npm/change-case.json) も同梱しています。上記のコマンドの case.json の代わりに examples/npm/change-case.json を指定すると、型検査だけなら npm ci の前でも実行できます。

パッケージ名にハイフンやスコープが含まれる場合は、引用符と識別子の別名を使用します。呼び出しは import を記述したファイル内だけで解決します。Web IR にはパッケージ名を含む関数名を記録します。0.21 以前の IR の修飾のない npm 命令は従来どおり Lodash に解決します。

- 非総称関数は String、bool、Array&lt;String&gt; の必須引数1〜8個と、これらの型の戻り値に対応します。省略可能な引数と末尾の可変長引数は渡しません。対応するオブジェクト、コールバック、Promise の範囲は次節を参照してください。
- `export =` は既定インポートに、名前付きエクスポートは名前空間インポートに変換します。既定エクスポートの関数そのものを呼ぶ形式には対応していません。型情報の生成は対象パッケージの JavaScript を実行しません。実行時は戻り値が宣言型と一致することを検査します。
- `--npm-bindings FILE` は繰り返し指定できます。同名パッケージの上書きは禁止です。指定した型情報はそのプロセスの対象プログラムだけに適用されます。IR 自体から新しいパッケージを登録することはできません。保存した IR を変換する場合も `python3 ir_ts.py input.json --npm-bindings case.json --target js` のように指定します。
- 型情報は実行権限を制限する仕組みではありません。信頼できるパッケージ、型情報、プログラムにのみ実行を許可してください。追加パッケージは CLI の型検査、JS・TS 変換、Node.js 実行の対象です。エディタ補完には [プロジェクトへの登録](packages.md#npm-依存の管理) が必要です。オフライン HTML は組み込みの2パッケージに限定しています。

#### オブジェクトとコールバックと Promise

[サンプル](../examples/npm/interop/main.uf)の unifer-labels は、[宣言](../examples/npm/interop/labels/index.d.ts)と[実装](../examples/npm/interop/labels/index.js)を同梱したローカルの npm パッケージです。次のコマンドはネットワークを使用しません。

```sh
npm ci --prefix examples/npm/interop --offline --ignore-scripts --no-audit --no-fund
python3 unifer.py --npm-bindings examples/npm/interop/bindings.json --run-js examples/npm/interop/main.uf
```

```unifer
import "npm:unifer-labels" as labels;

String title(String text, String prefix) {
    auto original = labels.create(text);
    auto next = await labels.transform(original, s => prefix + s.upper());
    return original.text + " -> " + next.text;
}
```

`title("unifer", "#")` の結果は `unifer -> #UNIFER` です。transform は受け取ったオブジェクトを変更します。呼び出し時にコピーするため、original.text は変化しません。サンプルの2行目では、同期の名前付き関数 visible を select に渡して空白の要素を取り除きます。

| TypeScript の宣言 | Unifer での扱い |
|---|---|
| `{text: string, active: boolean}` | 宣言順の名前付きタプル `(String text, bool active)` |
| `(text: string) => string` | 名前付き関数または式ラムダ。外側の値を参照可能 |
| `Promise<Label>` | `await` で取り出した名前付きタプル |
| `Promise<boolean>` | `await` で取り出した bool |

- レコードは必須のプロパティ2〜8個で、各フィールドは String、bool、`Array<String>` のいずれかです。入れ子のオブジェクト、クラス、メソッド、任意プロパティには対応していません。フィールド名は英字で始まる英数字とアンダースコアに限定し、constructor、prototype、then は使えません。配列もコピーします。戻り値は宣言したフィールドを自身のデータプロパティとして持つ必要があります。宣言外のフィールドは取り込みません。
- コールバックは引数1個の同期関数で、引数・戻り値はそれぞれ String または bool です。外部から渡された値を呼び出し時に検査します。コールバックのエフェクトと Npm の両方を推論します。非同期関数を同期コールバックに指定すると Web IR 生成時に失敗します。
- Promise は非総称関数の戻り値でのみ使えます。呼び出しの直前に `await` を書きます。Promise を変数に保持したり、spawn したりする操作には対応していません。既存のネットワーク用 Task とは別に扱い、Npm エフェクトを付けます。
- 生成した JS・TS の関数は、Promise を待つ処理を直接または間接的に呼ぶと非同期になります。呼び出さない関数は同期のままです。非同期の main を含むモジュールは `await run()` で完了を待てます。拒否された Promise は呼び出し元へ伝播し、解決された値には同期関数と同じ型検査が適用されます。

型情報を再生成する場合は、先に `npm ci --prefix examples/npm --ignore-scripts` を実行します。

```sh
node examples/npm/bindings.js --package unifer-labels examples/npm/interop/labels/index.d.ts create transform select > candidate.json
```

公開パッケージを使う例は [path-exists](../examples/npm/async/main.uf) を参照してください。新規プロジェクトには `add npm:path-exists@5.0.0 --exports pathExists` で登録できます。npm の呼び出し先は Node.js の権限で動作し、Unifer のファイル許可リストは適用されません。

#### 実行と配布

以下の依存関係の場所は単独のファイルを使う場合のものです。unifer.json に npm を登録した場合は、Node.js の実行ディレクトリと HTML 用ライブラリの検索起点がプロジェクト直下の `.unifer/npm` に切り替わります。追加の `--npm-bindings` との併用はできません。

- `--check`、`--effects`、JavaScript・TypeScript・Web IR の生成は依存パッケージを実行しません。パッケージを自動インストールする処理もありません。
- `--run-js` は入力ファイルのディレクトリで Node.js を起動し、生成コードの main を実行します。npm パッケージの初期化コードも Node.js の権限で実行されるため、信頼する依存関係だけを使用してください。Python インタプリタと C99 出力は npm 呼び出しに対応していません。
- `--emit-html` は入力ファイルと同じディレクトリの node_modules から、使用する組み込みパッケージのブラウザ用 JS と LICENSE を読みます。各ファイルの SHA-256 が固定バージョンの配布物と一致する場合だけ Web Worker 用のコードに同梱します。生成後はネットワーク不要です。
- JS と TS の出力には使用したパッケージの import 文が残ります。保存先からパッケージを解決できるようにしてください。TS のサンプルでは @types/lodash と @types/validator を使用します。

以下はリポジトリ直下で依存関係を準備し、生成した TypeScript を ES モジュールとして実行する例です。Node.js、npm と tsc が必要です。

```sh
npm ci --prefix examples/npm --ignore-scripts
python3 unifer.py --emit-ts examples/npm/main.uf > examples/npm/demo.mts
tsc --strict --target ES2020 --module NodeNext examples/npm/demo.mts
node --input-type=module -e "import {run} from './examples/npm/demo.mjs'; run()"
```

### HTML の共有と実行

文字列は引用符を付けずに入力します。文字列配列と真偽値配列は JSON 形式で入力します。整数配列は `[9007199254740993, -2]` のように10進整数を並べます。各整数を直接 BigInt に変換して入力時の丸めを防ぎます。

HTML は生成済みの JavaScript を Web Worker で実行します。BigInt と Blob URL を使った Worker に対応するブラウザで開いてください。関数と引数を変更でき、ソース表示欄から各形式のファイルを保存できます。ブラウザ上で Unifer の再コンパイルはできません。

実行は手動で中断できます。HTML 版には1回3秒、出力約10万文字の上限があります。メモリ使用量の制限はありません。配布時には、エントリーファイルのコメントも含むソースと、変換したすべての関数が埋め込まれる点に注意してください。
