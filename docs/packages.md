# 名前空間とパッケージ管理

## サンプルを実行する

Python 3.10 以上を使います。リポジトリ直下で次のコマンドを実行します。ネットワーク接続や外部パッケージは不要です。

```sh
python3 unifer.py pkg --project examples/shop tree
python3 unifer.py pkg --project examples/shop verify
python3 unifer.py --locked examples/shop
```

[shop](../examples/shop/main.uf) は retail と wholesale の両方が公開する price を呼び出します。最初の行に `[12, 8]`、次に合計の `20`、重複を取り除いた `tea, coffee`、最後に tea の出現回数 `2` が表示されます。

```unifer
import "std:math" as math;
import "pkg:retail" as store;
import "pkg:wholesale" as bulk;

void main() {
    println(math::sum([store::price(10), bulk::price(10)]));
}
```

## モジュールの呼び出しと use

```unifer
import "std:math";
use math.{sum, square as sq};

void main() {
    auto xs = [1, 2, 3];
    println(math.sum(xs)); 6
    println(math::sum(xs)); 6
    println(sum(math, xs)); 6
    println(sum(xs)); 6
    println(xs.map(math.square)); [1, 4, 9]
    println(sq(4)); 16
}
```

標準モジュールの別名を省略した場合は末尾の名前を使えます。上の math は std::math を指します。別名を明示した場合はその別名または元の完全な名前空間を使います。

| 書き方 | 解決規則 |
|---|---|
| `math.sum(xs)` | math がモジュール名なら sum を呼び出します。同名の引数やローカル変数があれば値側のメンバー呼び出しを優先します。 |
| `math::sum(xs)` | 名前空間を明示します。同名のローカル変数があってもモジュールを参照します。型名やパターンにも :: を使えます。 |
| `sum(math, xs)` | 先頭の位置引数がモジュール名のとき、そのモジュールの sum に残りの引数を渡します。math が値なら通常の引数です。 |
| `use math.sum;` | そのファイルで sum を直接使えます。 |
| `use math.{sum, square as sq};` | 複数の名前を選択し、必要に応じて別名を付けます。 |
| `use math.*;` | 参照可能な宣言を一括で取り込みます。名前の衝突を避けるには、個別指定と as を使います。 |

use は import の後、最初の宣言より前に置きます。区切りには :: も使えます。別のファイルへの再公開はありません。複数の異なる定義を同じ名前で取り込むと、未使用でも検査に失敗します。関数内ではローカルの束縛が優先されます。

モジュールは名前解決の段階で決まります。実行時に引数が増えることはありません。モジュール自体を変数に保存したり、実行中に切り替えたりすることはできません。関数は `auto f = math.sum;` のように値として扱えます。どの表記でも元の関数の型、アクセス範囲、効果が適用されます。

## 名前の解決

ライブラリの先頭に名前空間を 1 個宣言できます。宣言は import より前に置きます。名前空間の区切りは空白を挟まない `::` です。値のメソッド呼び出しには従来どおりドットを使います。

```unifer
namespace retail;

private int fee(int n) = n + 2;
public int price(int n) = fee(n);
```

- 同じ名前空間の定義は短い名前で参照できます。関数の引数、先に宣言したローカル変数、ラムダ引数が優先されます。別の名前空間の定義を使うには、名前空間を直接 import して、修飾名または use で取り込んだ名前を使います。別名の有効範囲はそのファイル内です。
- `import "lib/tax.uf" as tax;` のように名前空間を宣言したローカルファイルにも別名を付けられます。別名は元の名前を隠しません。無名のファイルは従来の共有スコープを使います。
- クラス、型別名、列挙型、列挙子、定数、関数に対応します。トップレベルの演算子定義は無名のファイルに限ります。名前空間付きのクラスではメンバー演算子を使えます。main は無名の起点ファイルに置きます。
- 別のパッケージに見えるのは public とアクセス指定のない公開宣言です。internal は同じパッケージ内、トップレベルの private は同じファイル内、package は同じパッケージの同じディレクトリ内に限ります。依存先の起点ではパッケージ名と同じ名前空間を宣言し、その内部のファイルは同じ名前空間かその配下に置きます。
- import、use、namespace はファイルローダーで処理します。REPL では使用できません。循環 import、同じ完全修飾名の別ファイルでの定義、名前空間の異なるパッケージ間での共有はエラーです。

## 標準ライブラリ

Option・Result とその列挙子は自動的に利用できます。Array、Map、Set、String の組み込み操作も従来どおりです。次のモジュールは必要なものだけを import します。例えば `import "std:collections" as seq;` と書くと `seq::unique(xs)` と `std::collections::unique(xs)` のどちらでも呼べます。

| モジュール | 公開関数 | 振る舞い |
|---|---|---|
| [std:math](../stdlib/math.uf) | clamp, sum, product, square | int の演算。clamp は下限が上限を超えると事前条件違反になり、上下限が等しい場合はその値を返します。空配列の合計は 0、積は 1 です。 |
| [std:text](../stdlib/text.uf) | words, isBlank, frequencies | 行、半角スペース、タブで単語を分けます。頻度集計は大文字と小文字を区別します。 |
| [std:collections](../stdlib/collections.uf) | unique, flatten, first, compact | 順序を保つ重複除去、1 段の連結、Option での先頭取得、None を除いた中身の取り出しです。 |
| [std:structures](../stdlib/structures.uf) | Queue, Stack, Deque, PriorityQueue | 取り出した値と残りの構造をペアで返します。 |
| [std:linear](../stdlib/linear.uf) | Vector, Matrix, Complex | rat を成分に持つベクトル、行列、複素数です。 |
| [std:stats](../stdlib/stats.uf) | median, variance, stddev | 中央値、母分散、母標準偏差を求めます。空配列なら None です。 |
| [std:io](../stdlib/io.uf) | readLines, writeLines | Result を返します。行末を除去して読み、LF 区切りで書きます。末尾に LF を追加しません。 |

IO の許可は [readText と writeText](values.md) と同じです。import だけで権限は増えません。readLines は FileRead、writeLines は FileWrite を呼び出し側に伝播します。

## 新しいプロジェクトを作る

```sh
python3 unifer.py pkg --project demo init demo
python3 unifer.py pkg --project demo/vendor/util init util --lib
python3 unifer.py pkg --project demo add vendor/util
```

demo/main.uf を次の内容に置き換えます。

```unifer
import "pkg:util";

void main() {
    println(util::identity(8));
}
```

```sh
python3 unifer.py pkg --project demo lock
python3 unifer.py --locked demo
```

--project の省略時は現在のディレクトリを使います。add に渡すパスはそのプロジェクトからの相対パスです。依存ライブラリはあらかじめプロジェクト内に配置します。init は既存のエントリーファイルの内容を保ち、既存のマニフェストは置き換えません。

| コマンド | 動作 |
|---|---|
| pkg init NAME [--lib] | unifer.json とアプリ用 main.uf またはライブラリ用 lib.uf を用意 |
| pkg add PATH | ローカルのマニフェストから名前と完全一致バージョンを取得し登録。同じパスで再実行するとバージョンを更新 |
| pkg remove NAME | マニフェストから依存を解除。ソースは残す |
| pkg tree | 各パッケージの名前、版、プロジェクト内のパス、直接の依存先を列挙 |
| pkg lock | 依存解決と検査に成功したら unifer.lock.json を生成・更新 |
| pkg verify | ロックとの一致を確認し、プログラムを検査。main は実行しない |
| --locked DIR | ロックとの一致を確認してから起点を実行。--check、--effects と併用可能 |

## バージョンと再現性

```json
{
  "name": "demo",
  "version": "0.1.0",
  "entry": "main.uf",
  "dependencies": {
    "util": {"path": "vendor/util", "version": "0.1.0"}
  }
}
```

名前は英字から始まる英数字とアンダースコアで、std は予約済みです。バージョンは 3 つの非負整数の完全一致です。各パスは宣言元を基準に解決します。プロジェクト外への参照、同名の複数パッケージ、循環依存、未登録の pkg: 参照は拒否します。パッケージは最大 128 個、深さは最大 32 です。ファイル数と容量には[モジュールの上限](modules.md)も適用されます。

ロックには全マニフェストの内容と、起点から実際に読み込む依存先の .uf および標準ライブラリの SHA-256 を記録します。UTF-8 の先頭 BOM と改行形式の違いは正規化されます。アプリ本体のソース、未使用の依存ファイル、インタプリタ本体はハッシュの対象外です。再現には同じバージョンのインタプリタと、依存ソースを含めたディレクトリ一式が必要です。

通常の実行はロックを要求しません。変更内容を確認した後で pkg lock を実行し、マニフェストとロックを一緒にバージョン管理してください。Unifer のローカル依存はダウンロードしません。

## npm 依存の管理

同じプロジェクトで複数の npm パッケージを組み合わせられます。型検査と補完には Python だけで十分です。パッケージの追加・復元には npm と Node.js が必要です。以下の [サンプル](../examples/npm/managed/main.uf) は Node.js 24 で検証しています。

```sh
python3 unifer.py --check examples/npm/managed
python3 unifer.py pkg --project examples/npm/managed install
python3 unifer.py pkg --project examples/npm/managed verify
python3 unifer.py --locked --run-js examples/npm/managed
```

サンプルが出力する最後の行は `['hello-unifer', 'type-script']` です。余白や大文字小文字の異なるラベルを揃えて、空文字と重複を取り除きます。

### 新しいプロジェクト

```sh
python3 unifer.py pkg --project tags init Tags
python3 unifer.py pkg --project tags add npm:lodash
python3 unifer.py pkg --project tags add npm:validator
python3 unifer.py pkg --project tags add npm:change-case@5.4.4 --exports camelCase kebabCase split
python3 unifer.py pkg --project tags tree
```

tags/main.uf をサンプルと同じ内容に書き換えたら、次のコマンドで依存関係を固定して実行します。

```sh
python3 unifer.py pkg --project tags lock
python3 unifer.py --locked --run-js tags
```

- 現在のディレクトリがプロジェクトのルートなら `pkg add`、`pkg remove`、`pkg install` は `add`、`remove`、`install` と省略できます。別のディレクトリを指定するときは `pkg --project DIR` を使います。
- Lodash と validator はバージョンと公開関数を固定しています。生成した TypeScript を検査できるように、対応する @types も取得します。
- 他の npm パッケージには完全なバージョンと関数名のリストを指定します。宣言ファイルは配布物内の types、typings、index.d.ts の順で指定先を決めます。必要に応じて `--types dist/index.d.ts` でパッケージ内のパスを指定します。宣言の変換には固定した TypeScript を一時的に使用します。必須引数と戻り値が String、bool、`Array<String>` の関数と、一部の総称配列関数に対応します。必須フィールド2〜8個のレコード、String または bool の引数を1個受け取って同じ範囲の型を返す同期コールバック、直接 await する Promise 戻り値も使えます。
- 登録済みのパッケージを変更する場合は `pkg --project tags remove npm:change-case` で登録を解除し、必要な版と公開関数を指定して追加します。変更後はプログラムを検査してから再度 lock を実行します。追加・削除時には残りの依存も解決し直すため、ロックの差分を確認してください。

### 保存と復元

`unifer.json` の npm に直接依存の版と追加関数の型情報を保存します。この欄があると、組み込みパッケージも含めて未登録の npm インポートを拒否します。追加先はプロジェクトのルートのみで、ローカル依存先による個別の npm 登録や `--npm-bindings` との併用には対応していません。npm 欄のない従来のプロジェクトは引き続き従来の規則で動作します。

`unifer.lock.json` には npm のロック情報も入ります。両方の JSON をバージョン管理に含めてください。別の環境では `pkg install` がロックを使って npm ci を実行します。npm のロック形式は v3、配布元は registry.npmjs.org、整合性情報は SHA-512 に対応します。JSON は各 256 KiB 以下、直接登録する npm パッケージは最大 64 件です。verify は依存情報と直接依存のインストール済みバージョンを照合します。展開済みの全ファイルの改変検査は行いません。

`.unifer/npm` は再生成される専用ディレクトリです。手書きのファイルを置かないでください。プロジェクト直下の package.json、package-lock.json、node_modules は変更しません。依存の取得には `--ignore-scripts` を指定し、エディタや型検査からはインストールしません。`--run-js` は Node.js の権限でパッケージを実行します。信頼するプロジェクトと依存に限って使用してください。

JS・TS 出力には npm の import が残ります。出力先からパッケージを解決できる場所で実行してください。オフライン HTML は引き続き Lodash と validator のみに対応します。

## npm ライブラリの作成

Unifer 0.51.0 では、ライブラリの入口に定義した関数を ESM の名前付きエクスポートとして使用できます。JS のみを使う利用側にも引数の型と個数の実行時検査が適用されます。以下の手順はリポジトリのルートで実行します。

### 依存のないライブラリ

```sh
python3 unifer.py pkg --project sample init Sample --lib
python3 unifer.py --check --build-lib dist/sample sample
python3 unifer.py --emit-ts sample
python3 unifer.py --build-lib dist/sample sample
npm pack ./dist/sample
```

新規プロジェクトには `namespace Sample;` と `public int identity(int value) = value;` を含む lib.uf が作られます。既存の lib.uf を使用する場合は、公開する関数を選び、unifer.json に library を追加してください。

```json
{
  "name": "Sample",
  "version": "0.1.0",
  "entry": "lib.uf",
  "dependencies": {},
  "library": {
    "name": "sample",
    "exports": ["identity"]
  }
}
```

- name は Unifer のパッケージ名、library.name は小文字の npm パッケージ名です。スコープ付きの名前も使えます。version は両者で共通です。
- library.exports には入口ファイルで宣言した公開関数の短い名前を1件以上指定します。名前空間は自動で解決します。非公開関数、重複名、main、default、then は指定できません。then は動的 import の戻り値と衝突するため予約しています。
- 総称関数や多重定義を公開する場合は、引数と戻り値の型が決まる関数を別名で用意してください。既定値を持つ引数も JS からはすべて渡します。
- main は不要です。プログラム全体を型検査し、出力は指定した関数とそこから使う処理に絞ります。ライブラリの import 時に main を実行しません。公開対象から外した関数の本体も型検査の対象です。

### ビルドと検査

| 操作 | 内容 |
|---|---|
| `--check DIR` | 宣言、型、効果、公開関数の名前と可視性を検査 |
| `--check --build-lib OUT DIR` | ライブラリへの変換と公開境界も検査。tsc、出力ファイル、npm のインストールは不要 |
| `--emit-js DIR`、`--emit-ts DIR` | library 設定がある場合に、公開関数の ES モジュールを標準出力へ生成 |
| `--build-lib OUT DIR` | PATH 上の tsc を使い、strict、NodeNext、ES2022 で JS と型宣言を同時に生成 |
| `npm pack ./OUT` | 出力ディレクトリからローカル配布用の .tgz を作成 |

出力は index.mjs、index.d.mts、package.json です。隠しファイル .unifer-library は再ビルド時の照合用です。出力先には専用ディレクトリを選んでください。前回の生成物に変更やファイルの追加がある場合は上書きを拒否します。型検査や tsc が失敗しても前回の出力は残ります。生成パッケージは private で、ビルドはレジストリに公開しません。

### 型と効果

int と nat は bigint に変換します。nat の引数は負数を拒否します。配列とタプルは readonly、Map と Set は ReadonlyMap と ReadonlySet です。タプルは宣言順に値を並べます。コレクションは境界でコピーします。rat は `{kind: "rat", n: 1n, d: 3n}` の形でも渡せます。分母は0以外です。クラスや遅延列など、処理系内部の状態が必要な型は公開境界に置けません。内部の計算には使えます。

非同期処理を待つ関数は Promise を返します。package.json の unifer.effects に公開関数ごとの推論結果を記録します。TypeScript の型検査は Unifer の効果を強制しません。Network、FileRead、FileWrite のように別途ホスト設定が必要な操作は、ライブラリ出力では診断します。依存する npm パッケージは利用先の Node.js の権限で動作します。

### 公開 API の互換性検査

リリース済みのライブラリと開発中の版を比較します。`--emit-api` は `library.exports` に指定した関数の契約を標準出力に書き出します。次の例では旧版のソースを `old-lib`、開発中のソースを `my-lib` に置きます。両方に同じ `library.name` が必要です。

```sh
python3 unifer.py --emit-api old-lib > api.json
python3 unifer.py --check-api api.json my-lib
python3 unifer.py --check-api api.json --api-json my-lib
```

比較用の `api.json` はリリースごとに保存します。検査の直前に開発中の版から作り直すと差分を検出できません。0.54.0 以降で作成した npm パッケージは `package.json` の `unifer.api` に同じ情報を含みます。`--check-api` にはこのファイルか、それを含むディレクトリも指定できます。0.53.0 以前の `unifer.effects` だけでは引数や失敗型が分からないため、旧版のソースで 0.54.0 の `--emit-api` を実行してください。

```sh
python3 unifer.py --check-api dist/my-lib --build-lib dist/my-lib my-lib
```

この例では既存の配布物を読み、互換性を保つ場合だけ再ビルドします。差分の検査は tsc の起動や出力先の変更より前に行います。初回は `--build-lib` 単独で作成できます。`--check` を併用すると変換まで検査し、書き込みません。比較だけなら npm 依存のインストールや tsc は不要です。`--locked` は通常どおり依存の復元状態も検査します。

| 変更 | 判定の理由 |
|---|---|
| 公開関数の追加、削除 | 追加は互換です。削除と改名は既存の import を壊します。 |
| 引数の個数、同期と Promise の切り替え | 呼び出し方が変わるため、いずれも非互換です。 |
| 外へ伝わる効果の追加 | `Console` や未捕捉の `DivisionByZero` などの追加は非互換です。削除は互換です。 |
| 戻り値の失敗型の拡大 | `return.Err` に新しい失敗型が加わると利用側の分岐が不足し得ます。縮小は互換です。 |
| 引数の失敗型の縮小 | 以前渡せた値が拒否されるため非互換です。拡大は互換です。 |
| 整数の引数 | `int` から `nat` に変わると負数を渡せなくなります。逆方向は互換です。 |

失敗型は上位型の関係を含めて比較します。`Never` は空集合です。`DivisionByZero` は `MathError` の範囲内です。入れ子の `Result` は `return.Ok.Err` のように位置を区別します。ほかの型変更は原則として非互換と判定します。`try` が捕捉した失敗は外へ伝わる効果に含めません。公開戻り値が初めから `Result<int, Failure>` の場合、その範囲内で実装の失敗が増えても型の差分はありません。

検査対象は npm 向けに変換された公開契約です。引数名、宣言順、内部関数の名前やパッケージの版番号だけを変更しても非互換にはなりません。通常の事前条件は `PreconditionViolation` の可能性として記録します。条件式の強弱、計算結果、依存パッケージの実際の挙動は判定しません。

比較が成立した場合、互換なら終了コード 0、非互換なら 1 です。比較用 JSON の不備やパッケージ名の不一致は 2 です。型検査やビルド自体も失敗することがあるため、自動処理で差分を分類するには `--api-json` を比較単独で使います。標準出力の `compatible` と `changes` を確認してください。各変更には公開名 `export`、位置 `path`、分類 `kind`、詳細 `detail`、非互換かを示す `breaking` が入ります。入力は UTF-8 の JSON（最大 256 KiB）です。比較元の JavaScript は実行しません。

### 利用側の診断

`--consumer APP` は、`pkg:` でライブラリを取り込む Unifer アプリの入口ファイルまたはプロジェクトを指定します。最後の引数には比較対象のライブラリを指定します。アプリとライブラリは、同じファイルを参照し、unifer.json の依存バージョンが一致している必要があります。推移的な依存も対象です。

```sh
python3 unifer.py --check-api examples/upgrade/api.json --consumer examples/upgrade examples/upgrade/calc
```

[旧版の契約](../examples/upgrade/api.json)では `compute` が返す失敗は `DivisionByZero` だけでした。[新版](../examples/upgrade/calc/lib.uf)では、配列の範囲外を表す `IndexOutOfBounds` とコンソール出力が加わっています。[アプリ](../examples/upgrade/main.uf)は両方に対応済みです。手元のコピーで `read` を次の定義に置き換えて、同じコマンドを再実行してください。

```java
int read(int i) where {} {
    auto result = find(i);
    return match (result) {
        Ok(n) => n,
        Err(DivisionByZero) => 0
    };
}
```

- `effect-bound` は `where {}` を指します。経路は `Calc::compute` から `println` に続きます。出力を許可する設計なら `where {Console}` を指定します。純粋性を保つ場合は呼び出し先を見直します。
- `missing-case` は `match` を指します。`Err(IndexOutOfBounds)` を処理する枝が必要です。条件付きの枝だけではその失敗を常に処理できません。
- 反対に失敗型が縮小すると、残っている枝に `impossible-case` が表示される場合があります。実際に渡される型を確認してから到達不能な枝を削除してください。

`--api-json` を追加すると、`compatible` に公開契約の比較結果、`consumer.ok` に現在の利用側の検査結果が入ります。`consumer.diagnostics` の `file`、`line`、`column` はファイルと 1 始まりの行・列です。列は Unicode コードポイント単位です。`items` は該当するパターンまたは効果、`hint` は対応の候補、`evidence` は確認できた経路です。構文や型の問題で検査を続けられない場合は `consumer.complete` が `false` になります。

終了コードが 0 になるには両方の検査に通る必要があります。`--build-lib` を併用すると、どちらかが失敗した時点でビルドを止めます。`--locked` を指定した場合は両プロジェクトのロックを検証します。

利用側では現在のソースを静的に検査します。アプリや旧版の JavaScript は実行しません。以前から存在する問題も報告されるため、検出された箇所すべてが今回の変更によるとは限りません。TypeScript の利用側は、生成した型宣言と `tsc --strict` で別途検査してください。

### 新旧の依存先での比較

旧版の Unifer ソースを入手できる場合は `--previous-lib OLD` と `--consumer APP` を組み合わせます。現在のアプリが `pkg:` で参照する新版のパッケージを最後に指定します。旧版は別のディレクトリに置きます。Unifer と npm のパッケージ名はそれぞれ新旧で一致する必要があります。

```sh
python3 unifer.py --previous-lib examples/upgrade/previous --consumer examples/upgrade examples/upgrade/calc
python3 unifer.py --previous-lib examples/upgrade/previous --consumer examples/upgrade --api-json --new-only examples/upgrade/calc
```

[旧版](../examples/upgrade/previous/lib.uf)は `DivisionByZero` を返す可能性があります。[新版](../examples/upgrade/calc/lib.uf)では `IndexOutOfBounds` と `Console` が加わります。更新前のアプリを再現するには、前節の `read` に差し替えてください。新規に `where {}` の超過と `Err(IndexOutOfBounds)` の不足が報告されます。さらに `Err(DivisionByZero)` の枝も取り除くと、その不足は既存の問題です。`--new-only` では同じ `match` のうち `Err(IndexOutOfBounds)` の不足だけが残ります。

| 表示 | 意味 |
|---|---|
| NEW | 旧版の検査が完了し、新版で初めて観測された問題 |
| EXISTING | 同じ位置で新旧両方にある問題 |
| RESOLVED | 新版の検査が完了し、旧版にだけあった問題 |
| UNKNOWN | 一方の検査を続行できず、問題の増減を確定できない |

比較単位は診断の位置と種類、該当する失敗パターンまたは効果です。同じ行に複数あれば項目ごとに数えます。呼び出し経路だけの変化は新規の問題になりません。分岐や効果以外のエラーは診断文も比較します。構文・型などのエラーで検査が中断した場合、未検査の範囲に問題がないとは判断できません。

- `--api-json` では `consumer.diagnostics` に現在の問題と `status`、`consumer.comparison` に旧版の判定 `previousOk`、完了状態 `previousComplete`、件数 `counts`、旧版だけの問題 `previousOnly` が入ります。`consumer.ok` と `consumer.complete` は新版の結果です。
- `--new-only` は利用側の診断の表示だけを絞ります。API の非互換、現在のアプリの問題、旧版の検査中断はいずれも終了コード 1 でビルドを止めます。解消された問題だけならビルドを妨げません。
- `--check-api FILE` を併用すると旧版の公開契約と FILE の一致も確認します。JSON だけでは以前の内部処理を復元できません。`--locked` はアプリと新旧のライブラリについて、各ディレクトリに保存されたロックを検査します。
- 依存先は間接参照でも切り替えられます。旧版と既存の別の依存関係で同名パッケージの参照先が衝突する場合は比較できません。アプリ自体の変更履歴や外部 JavaScript の実行結果は比較対象外です。

### 既存の npm パッケージを利用する例

[見出し ID の生成](../examples/npm/heading-ids/lib.uf)では change-case の kebabCase を利用します。依存の登録には上記の pkg add を使います。配布する package.json の dependencies には、公開関数から利用する npm パッケージの版を固定して記録します。

```sh
python3 unifer.py pkg --project examples/npm/heading-ids install
python3 unifer.py --locked --build-lib dist/ids examples/npm/heading-ids
npm pack ./dist/ids
```

作成した example-heading-ids-0.1.0.tgz と [consumer.mts](../examples/npm/heading-ids/consumer.mts) を別の空ディレクトリにコピーし、そこで以下を実行します。依存は npm install が取得します。利用側のビルドには TypeScript のみ、実行には Node.js と npm 依存が必要です。

```sh
npm install --ignore-scripts ./example-heading-ids-0.1.0.tgz
tsc --strict --target ES2022 --module NodeNext consumer.mts
node consumer.mjs
```

見出しは1回の呼び出し内で順に処理します。空の ID は section に置き換え、すでに使った ID には2から順に空いている番号を付けます。
