# Unifer

Unifer は、不変な値とクラスによるカプセル化を組み合わせた静的型付き言語の設計案です。型とエフェクトを推論し、明示した制約をコンパイル時に検査することを目指します。

**試作段階** — 仕様の一部を実行できる Python 製のインタプリタを収録しています。実行前に一部の型を検査します。一部のプログラムは JSON 形式の中間表現を経由して C99、TypeScript、JavaScript に変換できます。Web 向けには文字列、配列、Map、Set、Option、タプルに加え、クラスの継承、インターフェース、ジェネリクスも一部使えます。

Python 3.10 以上を使用します。通常の実行と型検査には外部パッケージは不要です。npm を使う例の実行には Node.js と依存パッケージを使用します。リポジトリ直下で実行してください。Windows では python3 を py に置き換えられます。

## 0.56.0 の変更点

**依存先を更新したとき、新たに発生した問題を利用側の既存の問題と区別できます。** 旧版と新版のソースを指定して、同じ Unifer アプリを 2 回検査します。依存バージョンやロックファイルの書き換えは不要です。

```sh
python3 unifer.py --previous-lib examples/upgrade/previous --consumer examples/upgrade examples/upgrade/calc
```

[更新例のアプリ](examples/upgrade/main.uf)は新版の失敗型に対応済みです。旧版で到達不能だった分岐が有効になり、解消が 1 件となります。API 自体は非互換のため、終了コードは 1 です。利用側の新規の問題だけを見るには `--new-only` を追加してください。[新旧の依存先での比較](docs/packages.md#新旧の依存先での比較)に判定方法を記載しています。

## 0.55.0 の変更点

**ライブラリの更新に合わせて、利用側の `match` と `where` をまとめて検査できます。** `--check-api` に `--consumer` で Unifer アプリを指定します。

```sh
python3 unifer.py --check-api examples/upgrade/api.json --consumer examples/upgrade examples/upgrade/calc
```

[更新例](examples/upgrade/main.uf)では、ライブラリが新たに `IndexOutOfBounds` を返し、`Console` を使います。以前の API と互換性がないため、終了コードは 1 です。アプリは両方に対応済みで、利用側の判定は `OK` です。[利用側の診断](docs/packages.md#利用側の診断)では、未対応のコードで問題の位置や発生元を確認する手順を説明します。

## 0.54.0 の変更点

**npm ライブラリの公開 API を前の版と比較できます。** たとえば `Result<int, DivisionByZero>` を返す関数に `IndexOutOfBounds` が加わると、`return.Err` に新しい失敗型があることを報告します。関数の外に伝わる効果が増えた場合は、発生元までの呼び出し経路を表示します。

```sh
python3 unifer.py --check-api examples/npm/heading-ids/api.json examples/npm/heading-ids
```

[公開 API の互換性検査](docs/packages.md#公開-api-の互換性検査)には、比較用 JSON の作成方法、互換性の判定基準、ビルド前に検査する手順を掲載しています。

## 0.53.0 の変更点

**`try` が捕捉する失敗を型で確認できます。** [配列から除数を選ぶ例](examples/effects/failures.uf)では、添字が範囲外の場合と、選んだ値が 0 の場合を区別します。

```java
int divideAt(int i) = 12 // [3, 0][i];

String describe(int i) = match (try divideAt(i)) {
    Ok(n) => $"value = {n}",
    Err(DivisionByZero) => "zero divisor",
    Err(IndexOutOfBounds) => "invalid index"
};
```

`try divideAt(i)` の型は `Result<int, DivisionByZero | IndexOutOfBounds>` です。最後の枝を削除すると、実行前に `missing Err(IndexOutOfBounds)` と報告します。例のファイルでは同じ型を `compute` の戻り値として明示し、別の関数で分岐します。

```sh
python3 unifer.py examples/effects/failures.uf
python3 unifer.py --explain-effects examples/effects/failures.uf
```

REPL で `:type try (1f32 / 0f32)` を入力すると、式を実行せずに `Result<f32, DivisionByZero | Overflow>` を確認できます。失敗の種類が確定する場合、生成する TypeScript と npm ライブラリの型宣言にも文字列リテラルの和型が残ります。

[失敗型の規則](docs/language.md#try-の結果型と網羅性)では、上位の型による一括処理、ガード、失敗のない式、従来のコードからの移行を説明します。

## 0.52.0 の変更点

**効果の発生元を追跡できます。** [コールバックの例](examples/effects/callback.uf)では、同じ関数でゼロ除算を処理しても、渡す関数によって出力の有無が変わります。

```sh
python3 unifer.py --explain-effects examples/effects/callback.uf
python3 unifer.py --explain-effects examples/npm/heading-ids
```

1 つ目の例で、位置情報を省いた抜粋を示します。

```text
quiet {}
  caught DivisionByZero: recover -> try -> f -> divide -> // divisor
report {Console}
  Console: recover -> try -> f -> logged -> println
  caught DivisionByZero: recover -> try -> f -> logged -> divide -> // divisor
```

`quiet` も `report` も失敗時に -1 を返します。`report` では割り算の前に入力を表示するため、Console が外に伝わります。`report` を `where {}` に変更すると、通常の検査でも許可されていない Console の経路と各式の位置が表示されます。

2 つ目の例では、見出しを処理する `headingIds` から `fold`、`insert` を通じて npm の `kebabCase` を呼ぶ経路を確認できます。効果の表示には npm パッケージのインストールは不要です。

型引数のない高階関数でも、渡す関数が静的に決まる場合は呼び出しごとにコードを生成できます。上のコールバック例は JS と C99 でも実行できます。関数を受け取るヘルパーは変換先で内部関数になり、npm ライブラリの公開関数には指定できません。

## 0.51.0 の変更点

**Unifer の関数を既存の TypeScript プロジェクトから使えます。** [ライブラリの作成と利用](docs/packages.md#npm-ライブラリの作成)に、公開範囲と型の制約、別のプロジェクトから検査する手順をまとめています。

[見出し ID の生成](examples/npm/heading-ids/lib.uf)は、npm の change-case を利用して表記を統一し、Unifer で ID の重複を解決します。ライブラリには main も TypeScript の補助コードも不要です。最初の検査は Python だけで実行できます。パッケージの復元とビルドには Node.js、npm と PATH 上の tsc を用意してください。

```sh
python3 unifer.py --check --build-lib dist/ids examples/npm/heading-ids
python3 unifer.py pkg --project examples/npm/heading-ids install
python3 unifer.py --locked --build-lib dist/ids examples/npm/heading-ids
npm pack ./dist/ids
```

作成したアーカイブを別のプロジェクトで `npm install ./example-heading-ids-0.1.0.tgz` としてインストールすると、次のように使えます。

```ts
import { headingIds } from "@example/heading-ids";

console.log(headingIds(["Intro", "Intro 2", "Intro", "設定", "設定"]));
// ["intro", "intro-2", "intro-3", "設定", "設定-2"]
```

次の開発方針と到達条件は[ロードマップ](docs/roadmap.md)にまとめています。

## 0.50.0 の変更点

[処理系の構成](docs/architecture.md) に、型検査、共通中間表現、Web・C99 出力の役割と検証手順をまとめています。名前付きタプルの比較、関数に渡す値の変換、分岐の結果、数千桁の整数の入出力を複数の実行方式で検証できます。Web と C99 の両方で `Set<rat>` を扱えるようになりました。たとえば 1/2 と 2/4 は同じ要素として数えます。ネイティブ実行では停止要求をコンパイラと実行プログラムに伝えます。

## ソースを整形する

```sh
python3 unifer.py fmt examples/web/draw.uf
python3 unifer.py fmt --check examples/web/draw.uf
python3 unifer.py fmt --write --indent 4 examples/web/draw.uf
```

既定では整形結果を標準出力に書きます。標準入力にはファイル名の代わりに `-` を指定します。
`--check` は差分のあるパスを表示し、差分なしで 0、差分ありで 1、構文や入出力のエラーで 2 を返します。
`--write` は指定したファイルをすべて構文検査してから、差分のあるファイルを順に更新します。
複数ファイルは `--check` と `--write` で指定できます。インデントの幅は 1〜16、既定は 4 です。

整形は行を結合・分割しません。モジュールの宣言、文字列、補間の内部、セミコロン以降のコメント、改行コードと UTF-8 BOM を維持します。依存先の解決と型検査は `python3 unifer.py --check ファイル名` で別途行います。

## ブラウザでカードを引く

[draw.uf](examples/web/draw.uf) は 1〜9 のカードから重複なしで 4 枚を引き、平均を有理数で計算します。

```sh
python3 unifer.py --emit-html examples/web/draw.uf > draw.html
```

生成した HTML を開き、score のシードを 42 にすると `[8, 1, 2, 9]` が出て平均は 5 になります。nextDay では日付の繰り上がり、fraction では分数の変換を試せます。[Web でのファイルと通信の扱い](docs/ir.md#web-の標準値とホスト機能)も参照してください。

## ブラウザで勝敗と得点を計算する

[scoreboard.uf](examples/web/scoreboard.uf) は、リバーシの黒石と白石の数を受け取ります。勝敗を enum と match で表し、64 マスを超える入力を where で検出します。占有率と黒石の割合には rat を使います。

```sh
python3 unifer.py examples/web/scoreboard.uf
python3 unifer.py --emit-html examples/web/scoreboard.uf > scoreboard.html
```

生成した HTML をブラウザで開き、report の引数に 36 と 24 を入れると `Black wins by 12` を返します。blackShare で 1 と 2 を入力すると、分数のまま `1/3` を返します。[Web の型と呼び出し規約](docs/ir.md#web-の数値と関数呼び出し)も参照してください。

## 反復と Web 変換を試す

```sh
python3 unifer.py examples/loops.uf
python3 unifer.py --run-js examples/web_scores.uf
python3 unifer.py --emit-html examples/web_scores.uf > scores.html
```

[反復の例](examples/loops.uf)では、直接の末尾再帰と複数の状態を受け渡す loop で、1 から 10,000 までの和を計算します。どちらも 50005000 を出力します。

[得点の例](examples/web_scores.uf)では、JSON を読み込み、クラスの配列を得点順に並べ替えます。生成した HTML で report を選択し、`{"score": 42}` と入力すると `Score: 42` を返します。壊れた JSON は `InvalidJson`、得点がない場合や整数でない場合は、この例で指定した既定値の 0 になります。JavaScript の直接実行には Node.js を使用します。

## 遅延列と並列処理を試す

```sh
python3 unifer.py examples/lazy.uf
python3 unifer.py examples/parallel.uf
python3 unifer.py --parallel-processes examples/parallel.uf
python3 unifer.py --emit-html examples/web_pipeline.uf > pipeline.html
```

[遅延列の例](examples/lazy.uf)では無限列から偶数を選び、最初の 5 個の平方を求めます。[並列処理の例](examples/parallel.uf)では関数のメモ化と順序を保つ並列変換を試せます。[遅延列、メモ化、並列処理](docs/lazy.md)に、終了条件と実行方式の選び方をまとめています。

[Web 向けの例](examples/web_pipeline.uf)を変換して pipeline.html をブラウザで開くと、フィボナッチ数列、メモ化、並列処理をオフラインで試せます。関数一覧から oddSquares を選んで整数の配列を入力すると、奇数だけを取り出して元の順に平方を返します。生成したモジュールを組み込む方法は [Web 向けの変換](docs/ir.md#遅延列と並列処理) を参照してください。

## データ構造と数値計算を試す

```sh
python3 unifer.py examples/structures.uf
python3 unifer.py examples/linear_stats.uf
python3 unifer.py --test examples/toolkit.uf
python3 unifer.py --bench 100 examples/toolkit.uf
python3 unifer.py --emit-html examples/web_labels.uf > labels.html
```

[キューの例](examples/structures.uf)では取り出し後の残りと元のキューを比較できます。[線形代数と統計の例](examples/linear_stats.uf)では行列の積と分散を計算します。[日時・正規表現の例](examples/toolkit.uf)には個別に実行できるテストが含まれます。[ラベルの例](examples/web_labels.uf)はブラウザでも試せます。

[型と操作のリファレンス](docs/toolkit.md)に、統計量の定義、日時の単位、ディレクトリのアクセス許可、テストの検出条件をまとめています。

## 標準ライブラリを試す

```sh
python3 unifer.py examples/library.uf
python3 unifer.py --emit-html examples/web_inputs.uf > inputs.html
```

[乱数と JSON の例](examples/library.uf)ではシード付きのサイコロとカードのシャッフル、JSON の往復を試せます。[入力と配列の例](examples/web_inputs.uf)は生成した inputs.html からも実行できます。score を選び、45、101、abc をそれぞれ入力すると、90、0、0 になります。

```unifer
int score(String text) =
    text.toIntOrNone()
        .filter(n => 0 <= n <= 100)
        .map(n => n * 2)
        .orElse(0);
```

[標準操作の一覧](docs/values.md#入力と変換)と[Web 変換の対応範囲](docs/ir.md#web-向けの変換)を参照してください。

## ブラウザで関数を試す

```sh
python3 unifer.py --emit-html examples/web.uf > web.html
```

生成した web.html をブラウザで開くと、[サンプル](examples/web.uf)の main が実行されます。関数を damage に切り替え、hp に 100、amount に 27 を入力して実行すると、結果は 73 です。HTML には入力ソースと生成コードが含まれ、オフラインでも動作します。

単独のモジュールを生成するには `--emit-ts` または `--emit-js` を使います。Web 向けの基本型は int、bool、String で、関数は void も返せます。[Web 向けの変換と呼び出し方](docs/ir.md#web-向けの変換)に詳しい手順があります。

[文字列と配列の例](examples/web_text.uf)では、文字列を行と単語に分け、前後の空白と空の単語を取り除きます。次のコマンドで生成した words.html を開き、words を選ぶと、複数行の入力を試せます。

```sh
python3 unifer.py --emit-html examples/web_text.uf > words.html
```

```unifer
String clean(String s) = s.trim().lower();

Array<String> words(String text) =
    text.lines()
        .flatMap(line => line.replace("\t", " ").split(" "))
        .map(clean)
        .filter(word => !word.isEmpty());
```

[配列の基本操作](docs/values.md#配列の基本操作)を使うと、複数の位置をまとめて更新できます。たとえばリバーシの着手では、新しく置く位置を反転対象に加えて、すべてを手番の色にします。元の盤面は履歴に残せます。

```unifer
Array<int> place(Array<int> cells, int player, int at, Array<int> flips) {
    auto targets = flips.append(at);
    return cells.updatedAll(targets, player);
}
```

[並べ替え、グループ化、整数範囲の例](examples/queries.uf)は `python3 unifer.py --emit-html examples/queries.uf > queries.html` で生成します。queries.html を開くと、leaders で重複を除いた上位3件を、byLength で文字数ごとに分けた単語を確認できます。

```unifer
Array<int> leaders(Array<int> scores) =
    scores.unique().sortedDescending().take(3);

Map<int, Array<String>> byLength(Array<String> words) =
    words.groupBy(word => word.length());

int total(Range numbers) = numbers.sum();
```

[単語集計の例](examples/web_counts.uf)を使うと、Map、Set、Option、タプルをまとめて試せます。

```sh
python3 unifer.py --emit-html examples/web_counts.uf > counts.html
```

counts.html で report を選び、`Red blue red` を入力すると、初出順に red が2回、blue が1回と表示されます。lookup では検索語に red を指定すると `Some(2)`、green を指定すると `None` が返ります。

[クラスとインターフェースの例](examples/web_knight.uf)では、同じ関数に騎士か斥候を渡し、実装の違いを確認できます。

```sh
python3 unifer.py --emit-html examples/web_knight.uf > knight.html
```

knight.html で remaining を選び、player の生成関数を knight と scout で切り替えてください。HP が100で攻撃量が12の場合、騎士は防御力4で残り92、斥候は残り88です。[JavaScript からの呼び出し方と対応範囲](docs/ir.md#クラスとインターフェース)も参照してください。

[ジェネリクスの例](examples/web_boxes.uf)では、同じ `Box<T>` に整数、文字列、配列を入れられます。

```sh
python3 unifer.py --emit-html examples/web_boxes.uf > boxes.html
```

```unifer
String badge(int score, String prefix) {
    auto label = intBox(score).map(x => $"{prefix} {x}");
    return label.get();
}
```

boxes.html で badge に 95 と Score を渡すと、`Score 95` が返ります。map に渡した関数は整数を文字列に変換するので、label の型は `Box<String>` になります。[型引数の決定と公開範囲](docs/ir.md#ジェネリクスのweb変換)も参照してください。

## npm をプロジェクトに追加する

[タグの正規化](examples/npm/managed/main.uf)は change-case、validator、Lodash を併用します。プロジェクトに登録した関数には型検査とエディタ補完が効きます。取得前でも `--check` を実行できます。復元と実行には npm と Node.js が必要です。

```sh
python3 unifer.py --check examples/npm/managed
python3 unifer.py pkg --project examples/npm/managed install
python3 unifer.py --locked --run-js examples/npm/managed
```

最後の行に `['hello-unifer', 'type-script']` と表示されます。新しいプロジェクトでは次のように使う関数を登録します。

```sh
python3 unifer.py pkg --project tags init Tags
python3 unifer.py pkg --project tags add npm:lodash
python3 unifer.py pkg --project tags add npm:validator
python3 unifer.py pkg --project tags add npm:change-case@5.4.4 --exports camelCase kebabCase split
python3 unifer.py pkg --project tags tree
python3 unifer.py pkg --project tags lock
```

プロジェクト直下なら `python3 /path/to/unifer.py add npm:lodash` と短く書けます。登録・削除と復元、対応する型と制約は[パッケージ管理](docs/packages.md#npm-依存の管理)を参照してください。

### Promise を返す関数を呼び出す

[path-exists を使う例](examples/npm/async/main.uf)は、外部関数が返す `Promise<boolean>` を `await` で受け取ります。

```unifer
import "npm:path-exists" as paths;
bool exists(String file) = await paths.pathExists(file);
```

```sh
python3 unifer.py pkg --project examples/npm/async install
python3 unifer.py --locked --run-js examples/npm/async
```

サンプルは `true` と `false` を順に表示します。相対パスは管理対象の `.unifer/npm` が基準です。npm に渡すコードは Node.js の権限で動きます。

[同梱のローカルパッケージを使う例](examples/npm/interop/main.uf)では、名前付きタプルとオブジェクトの変換、同期コールバック、Promise を一緒に試せます。[対応する型と実行手順](docs/ir.md#オブジェクトとコールバックと-promise)を参照してください。

## npm パッケージを組み合わせる

[サンプル](examples/npm/main.uf) は validator でメールアドレス前後の空白を取り、形式に合う項目を残してから Lodash で重複を除きます。メールの送信やアドレスの実在確認は行いません。

```unifer
import npm::lodash;
import npm::validator as check;

Array<String> recipients(Array<String> entries) {
    auto cleaned = entries.map(s => check.trim(s));
    return lodash.uniq(cleaned.filter(s => check.isEmail(s)));
}

void main() {
    println(recipients([" a@example.org ", "invalid", "a@example.org"]));
}
```

出力は `['a@example.org']` です。リポジトリ直下で次のコマンドを実行してください。型検査は依存パッケージをインストールする前でも実行できます。

```sh
python3 unifer.py --check examples/npm/main.uf
npm ci --prefix examples/npm --ignore-scripts
python3 unifer.py --run-js examples/npm/main.uf
python3 unifer.py --emit-html examples/npm/main.uf > demo.html
```

生成した demo.html はオフラインで使えます。組み込みの型情報は Lodash の18関数と validator の15関数に対応します。

別のパッケージを使う場合は、TypeScript の宣言ファイルから必要な関数だけを選びます。次の例では上記の npm ci でインストールした change-case の型情報を生成します。case.json を確認してから [3パッケージを併用する例](examples/npm/custom.uf) を実行してください。

```sh
node examples/npm/bindings.js --package change-case examples/npm/node_modules/change-case/dist/index.d.ts camelCase kebabCase split > case.json
python3 unifer.py --npm-bindings case.json --check examples/npm/custom.uf
python3 unifer.py --npm-bindings case.json --run-js examples/npm/custom.uf
```

追加の型情報はコマンド単位で有効です。対応する型、宣言ファイルの扱い、実行時の注意点は [npm 連携](docs/ir.md#npm-連携)を参照してください。

## ネイティブ実行を試す

通常のインタプリタは Python の標準ライブラリで動作します。実験的なネイティブ実行には C99 コンパイラと GMP の開発用ファイルを用意してください。以下は Linux での例です。

```sh
python3 unifer.py --run-native examples/battle.uf
python3 unifer.py --emit-c examples/web/scoreboard.uf > scoreboard.c
cc -std=c99 -O2 scoreboard.c -lgmp -o scoreboard
./scoreboard
```

`--run-native` は一時ディレクトリでビルドして実行します。`--emit-c` はランタイムを含む C ソースを標準出力へ書きます。リバーシの集計例の最初の出力は `Black wins by 12` です。生成した実行ファイルは Python や Node.js を起動しません。GMP を共有リンクした場合、実行環境にもそのライブラリが必要です。

配列と高階関数、クラス、enum、契約、有理数などの[ネイティブ変換の対応範囲](docs/ir.md#c99-を直接生成する)を確認してください。未対応の命令があると変換時にエラーになります。

### ファイルから単語を集計する

`wordcount.uf` は単語を小文字にそろえ、Map と Set で出現数と初出順を記録します。Linux では以下の手順で入力と出力を実行ごとに指定できます。

```sh
dir=$(mktemp -d)
printf 'Red blue red\n猫 Blue 猫 猫\n' > "$dir/words.txt"
python3 unifer.py --run-native --allow-read "$dir/words.txt" --allow-write "$dir/counts.txt" examples/wordcount.uf
cat "$dir/counts.txt"
```

集計結果は順に `red: 2`、`blue: 2`、`猫: 3` です。読み書きの許可は既定で無効です。UTF-8 の通常ファイルを 4 MiB まで扱い、書き込みは新規作成に限ります。ファイルの指定には POSIX の O_NOFOLLOW が必要です。生成した実行ファイルにも同じオプションを渡せます。

### スカラー IR の変換

従来の int と bool に限定したスカラー IR は、次のように JSON を経由して変換できます。

```sh
python3 unifer.py --emit-ir-json examples/scalar.uf > scalar.json
python3 ir_c.py scalar.json > scalar.c
cc -std=c99 -O2 scalar.c -lgmp -o scalar
./scalar
```

[サンプル](examples/scalar.uf)では、再帰呼び出しで 50 の階乗を求め、負数の除算・剰余と短絡評価を確認します。生成した実行ファイルには Python や Unifer のソースは不要です。対応する型と命令、GMP への依存、検査範囲については[スカラー IR](docs/ir.md#スカラー-ir-と-c99-への変換)を参照してください。

## 中間表現を確認する

通常は型と効果を検査した後、ブロックと式を[中間表現](ir.py)に変換して実行します。次のコマンドは順に、main を呼ばずに命令列を表示し、既定の方式で実行し、比較用に構文木を直接評価します。

```sh
python3 unifer.py --emit-ir examples/generics.uf
python3 unifer.py --engine ir examples/generics.uf
python3 unifer.py --engine ast examples/generics.uf
```

式ごとに一時変数と命令番号が分かれます。`ast` は既存の評価器に渡す操作です。連続する `with` や、ローカル変数と関数を経由する一部の更新では、一意に所有されているフィールド領域を再利用できます。`reuse` は解析で選んだ候補を表します。定数計算、分岐の除去、更新の最適化を無効にするには `--no-opt` を指定します。対象範囲と最適化の例は[中間表現と最適化](docs/ir.md)を参照してください。

## 実行前の検査と数値変換

- 関数を返す `Option.orElse` と `Result.orElse` では、通常値と代替値の両方が呼び出し候補になります。関数を取り出した後の呼び出しには両方の効果が伝播します。仮想メソッドをコールバックに渡す場合も、可能な実装の効果を合わせます。
- 型変数 T に対する順序比較には `where T: Comparable<T>` を指定します。呼び出し元が別の型変数を渡す場合、その型変数にも制約が必要です。
- `int(s)` で文字列を整数に変換できない場合と、実行時に整数でない指数を渡した場合は DomainError になります。`try int("abc")` は `Err(DomainError)` を返します。`2 ** 0.5` のように指数が単独の非整数の十進小数リテラルなら、型検査で拒否します。
- `with` では同じフィールドを二度指定できません。フィールド初期値から後続のフィールドは参照できません。`this.field` への代入はコンストラクタでのみ使用できます。
- 試作版の main は型引数と仮引数を持ちません。
- `abs(_)`、`int(_)`、`println(_)` は関数値として渡せます。`[-1, 2].map(abs(_))` は整数の配列 `[1, 2]` を返します。`["1", "2"].map(int(_))` は文字列を変換するため、検査器は `DomainError` の可能性を推論します。

独立型は名前空間を含む型名で識別します。`distinct type UserId = int;` と `distinct type OrderId = int;` を定義した場合、`UserId(1) === OrderId(1)` と `UserId(1) === 1` は false です。`==` は従来どおり基底値を比較します。型別名 `type UserKey = UserId;` は新しい識別情報を作りません。独立型の構築条件は基底型の value を使って検査します。

関数を入れた Option、Result、配列、タプルの型を明示しても、検査器は判明している呼び出し候補を保持します。Map、Set、with による更新や同じ型変数への複数の引数からも効果を集めます。更新前の候補も含むため、実際に呼ばれる関数より広い効果を推論することがあります。

## 数値リテラルと精度

0.9.0 で接尾辞のない小数の型が rat から real に変わりました。以前の正確な計算を維持するには、たとえば `0.1` を `0.1r` に変更します。十進数を含むオーバーロードの選択にも影響します。

| 表記 | 型 | 意味 |
|---|---|---|
| `1` | int | 整数 |
| `1r`、`0.1r`、`1 / 3` | rat | 正確な有理数 |
| `1.0`、`1f`、`1.0f` | real | 十進近似値。既定は有効数字34桁 |
| `1f32`、`1.0f64` | f32、f64 | 固定幅の二進近似値 |

```java
rat x = 1;
println(x == 1.0);   true
println(x === 1);    false
println(x === 1.0);  false
println(x === 1r);   true
```

[数値の例](examples/precision.uf)を `python3 unifer.py --precision 50 examples/precision.uf` で実行できます。`1 / 3` は正確な分数、`1 / 3f`、`sqrt(2)`、`pi` は指定した有効桁数での近似値です。通常の比較は保持値を使います。絶対誤差を指定するには `approxEqual(x, y, tolerance: 0.000001r)` を使います。[数値型と精度の規則](docs/language.md)を参照してください。

## 標準ライブラリとパッケージ

[呼び出し方の例](examples/module_calls.uf)では、標準ライブラリを `import "std:math";` で読み込みます。`math.sum(xs)`、`math::sum(xs)`、`sum(math, xs)` は同じ関数を呼び出します。`use math.sum;` を指定すれば `sum(xs)` とも書けます。

`python3 unifer.py --locked examples/shop` は、同じ名前の関数を持つ二つのパッケージを別名で呼び分けます。標準の math、text、collections、io は必要なものだけを import します。[プロジェクトの作成、依存関係の管理と名前空間](docs/packages.md) に CLI とアクセス範囲をまとめています。

## テキストファイルの単語を集計する

`python3 unifer.py --allow-read examples/words.txt --allow-write counts.txt examples/wordcount.uf` で、UTF-8 の入力を集計して counts.txt を新規作成します。既存ファイルは上書きできません。[Map、Set、文字列操作と読み書きの仕様](docs/values.md)を参照してください。

## 複数ファイルで試す

`python3 unifer.py examples/party/main.uf` で、別ファイルのクラスと関数を読み込む例を実行できます。[import の規則と配列検索](docs/modules.md)を参照してください。

## 対話モードで試す

`python3 unifer.py` または `python3 unifer.py --repl` で起動します。Windows では `py unifer.py` を使えます。main は不要です。

```text
uf> 1 / 3 + 1 / 6
0.5
uf> auto xs = [1, 2, 3]
uf> int square(int x) = x * x
uf> xs.map(square).fold(0, (a, b) => a + b)
14
uf> :type xs.map(square)
Array<int, 3>
uf> :effects println(42)
{Console}
uf> try (1 / 0)
Err(DivisionByZero)
```

入力の最後のセミコロンは対話モードに限り省略できます。括弧が開いている間は `... ` の後に入力を続けられます。ブロック内の各文には通常どおりセミコロンが必要です。

| コマンド | 動作 |
|---|---|
| `:type 式` | 実行せずに推論した型を表示。未確定の場合は ? |
| `:effects 式` | 実行せずに推論した効果を表示 |
| `:cancel` | 途中の入力を破棄 |
| `:reset` | 保持している値と宣言を消去 |
| `:help` | コマンド一覧を表示 |
| `:quit`、`:q` | 終了 |

成功した定義はセッション中保持されます。入力ごとに既存の宣言も再検査しますが、以前の初期化式や出力は再実行しません。同じ名前を再定義する場合は先に `:reset` を実行してください。失敗した入力の定義は残りません。実行済みの出力や通信は取り消されません。

標準入力をパイプで渡すとプロンプトを表示しません。エラーは標準エラー出力に書き、次の入力を受け付けます。通信の設定にはファイル実行と同じ `--responses` または `--allow-url` を使用します。

## サンプルを実行する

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
| 出力を実行テストで確認 | status、numbers、effects、tuples、constraints、delivery、player、battle、generics、containers、arrays、locals、dispatch |
| オフライン応答を使って出力を確認 | tasks |

[インタプリタ](unifer.py)は [EBNF](grammar/unifer.ebnf) から[共通パーサー](grammar/parser.py)が構築する構文木を検査し、式の命令列と構文木の評価を併用します。整数と有理数、関数、範囲、foreach、タプル、文字列補間、契約の一部に対応します。実行テストは `python3 -m unittest discover -s tests` で確認できます。

- 通常の where を実行時に検査します。where debug は --debug 指定時のみ検査します。
- ジェネリクスや効果上限の静的検査は部分的です。distinct type は構築条件を検査し、実行時にも型名と基底値を保持します。トップレベルとローカルの const は実行前に評価します。
- インターフェース同士の継承、ユーザー定義の非同期関数、ローカル関数のオーバーロードなどは未対応です。対応するサンプルに現れる構文でも、すべての組み合わせを実装しているわけではありません。再帰深度や数値の大きさは実行環境の制限を受けます。

### 非同期タスクを試す

```sh
python3 unifer.py --responses examples/responses.json examples/tasks.uf
```

[サンプル](examples/tasks.uf)は `started`、`Hello from Unifer!` の順に出力します。`--responses` は URL をキー、応答文字列を値とする JSON を読み、外部通信を行いません。空のオブジェクト `{}` を指定すると、取得失敗を `try await` が捕捉し、2 行目は `unavailable` になります。

実際の通信には `--allow-url` で HTTPS URL を完全一致で指定します。複数指定でき、リダイレクトには追従しません。GET の応答は UTF-8、最大 1 MiB、ソケットのタイムアウトは 5 秒です。どちらのオプションも指定せず main に Network が推論された場合、実行前に診断します。

### プログラムを実行せずに検査する

```sh
python3 unifer.py --check examples/battle.uf
python3 -m unittest discover -s tests
```

[型検査](typecheck.py)は通常実行でも定数の初期化や main より前に行います。--check は検査だけで終了し、成功時は何も出力しません。診断にはファイル、行、列が付きます。変数の初期値、関数やメソッドの引数と戻り値、フィールド、条件、数値演算、タプルの添字など、型を特定できる範囲を検査します。呼ばれない関数や選択されない分岐も対象です。

文字列の添字アクセスは String を返します。foreach と in は配列、範囲、文字列、Map のキー、Set の要素を扱います。bool は数値として扱えません。配列やタプルの比較でも bool と整数を区別し、`===` では各要素の実行時の型も比較します。たとえば `[1] == [1.0]` は true、`[1] === [1.0]` は false です。

min と max には複数の値または 1 つの列を渡せます。列を渡すと空の場合に IndexOutOfBounds が発生するため、推論する効果にも含まれます。

初版は型が未確定な箇所の判定を保留します。特にジェネリック関数、部分適用・高階関数、固定長整数、配列長、効果の検査は不完全です。検査成功は実行可能性や型安全性全体の保証にはなりません。

### ローカル関数と型の別名

```java
type Point = (int x, int y);
type Scores = Array<int>;

Scores score(Scores items, int bias) where {} {
    const int scale = 2 * 3;
    int adjust(int n) = n * scale + bias;

    return items.map(n => {
        typeOf(n) adjusted = adjust(n);
        return adjusted;
    });
}
```

`python3 unifer.py examples/locals.uf` は座標 (3, 4) を変換し、`[19, 25]` を出力します。ローカル関数は宣言時に見えている値を捕捉し、自分自身を呼び出せます。ブロック形式のラムダは return で値を返します。どちらも本体の効果を呼び出し時に計上します。

- `type` は型注釈で使える別名です。別名の連鎖は展開し、循環は拒否します。独立した型には `distinct type` を使います。
- 変数・定数の型に書く `typeOf(expr)` は expr を実行しません。関数のシグネチャでの使用や、和型を表す別名は未対応です。
- 試作版はトップレベルとブロック内の const を `--check` でも評価します。以前の定数や評価可能な関数を使えます。実行時の引数への依存、出力、未処理の失敗は診断します。クラス内定数は未対応です。
- 近似値を正確型の引数に渡す場合、保持値の明示変換には `rat(x)` を使います。最初から正確な小数を指定するには r を付けます。

### 配列と関数合成

```java
int double(int x) = x * 2;
int increment(int x) = x + 1;
int add(int a, int b) = a + b;

void main() {
    auto pair = [2, 3];
    auto values = [1, ...pair, 4, 5];
    auto score = double >> increment;
    auto total = values
        .filter(x => x % 2 != 0)
        .map(score)
        .fold(0, add);
    println(total); 21
}
```

`python3 unifer.py examples/arrays.uf` は 21、5、12 を順に出力します。奇数の 1、3、5 を 3、7、11 に変換し、左から加算します。元の配列は保持されます。

| ドット記法 | 関数記法 | 結果 |
|---|---|---|
| `xs.map(f)` | `map(xs, f)` | 各要素に f を適用した同じ長さの配列 |
| `xs.filter(p)` | `filter(xs, p)` | p が true を返す要素を元の順に並べた配列 |
| `xs.any(p)` | `any(xs, p)` | いずれかが条件を満たすか |
| `xs.all(p)` | `all(xs, p)` | すべてが条件を満たすか |
| `xs.count(p)` | `count(xs, p)` | 条件を満たす要素数 |
| `xs.find(p)` | `find(xs, p)` | 最初の一致を表す Some または None |
| `xs.flatMap(f)` | `flatMap(xs, f)` | f が返す配列を順に連結した配列 |
| `xs.partition(p)` | `partition(xs, p)` | 条件を満たす配列と満たさない配列の組。どちらも元の順序を保つ |
| `xs.takeWhile(p)` | `takeWhile(xs, p)` | 先頭から条件を満たし続ける間の要素 |
| `xs.dropWhile(p)` | `dropWhile(xs, p)` | 最初に条件を満たさない要素から末尾まで |
| `xs.mapIndexed(f)` | `mapIndexed(xs, f)` | 0 始まりの int 添字と要素を順に f に渡した結果の配列 |
| `xs.scan(seed, f)` | `scan(xs, seed, f)` | 初期値と各ステップの累積値を並べた、元より 1 要素長い配列 |
| `xs.sortedBy(f)` | `sortedBy(xs, f)` | キーの昇順。降順には sortedByDescending を使う |
| `xs.uniqueBy(f)` | `uniqueBy(xs, f)` | キーごとの先頭要素 |
| `xs.groupBy(f)` | `groupBy(xs, f)` | キーから要素の配列への Map |
| `xs.countBy(f)` | `countBy(xs, f)` | キーから出現回数への Map |
| `xs.sumOf(f)` | `sumOf(xs, f)` | 各要素に f を適用した結果の合計 |
| `xs.fold(seed, f)` | `fold(xs, seed, f)` | 左から f に累積値と要素を渡した最終値。空なら seed |

`f >> g` は単項関数を左から合成します。合成した関数を呼び出した時点で f、g の順に本体を実行します。各段の効果は呼び出し側に伝播します。整数同士の `>>` と `<<` はシフトで、負のシフト量は DomainError です。

`[...xs, ...ys]` は長さが未確定の配列にも使えます。`add(...pair)` のような固定引数への展開は長さが静的に分かる配列またはタプルに限ります。試作版では 1 回の引数展開は最大 65,536 個です。詳細は[式と型の仕様](docs/language.md)を参照してください。

### ジェネリック関数と高階関数

```sh
python3 unifer.py examples/generics.uf
python3 unifer.py --effects examples/generics.uf
```

[generics.uf](examples/generics.uf) は順に `score=45`、`9`、`finish` を出力します。

```text
U apply<T, U>((T) -> U f, T x) where {effectOf(f)} = f(x);
T twice<T>((T) -> T f, T x) where {effectOf(f)} = f(f(x));
```

apply は入力と出力を別々に推論します。twice では 1 回目の戻り値が 2 回目の引数に適合する必要があります。型を明示する場合は `apply<int, String>(x => $"score={x}", 45)` と書きます。自由関数の明示的な型引数は実行前に検査し、実行時には同じ関数本体を使います。

通常の引数から型を決めた後、コールバックの入力型を使ってラムダ本体を検査します。型引数の個数、不一致、未確定の型引数を診断します。関数値の型と呼び出し先を追跡し、渡した関数の効果を effectOf に反映します。複雑な型の共通型探索、任意のインターフェース制約、メソッドへの明示的な型引数指定は未対応です。Comparable の検査対象は組み込みの整数、有理数、文字列です。

### 関数と演算子のオーバーロード

トップレベル関数、メソッド、通常のコンストラクタは引数型の並びで区別します。[vectors.uf](examples/vectors.uf) では、整数とベクトルの表示を同じ名前の `show` にまとめています。ドット記法でも同じ候補から選びます。

```unifer
class Vector(public int x, public int y) {
    public Vector operator +(Vector other) = new Vector(x + other.x, y + other.y);
}

Vector operator *(Vector v, int k) = new Vector(v.x * k, v.y * k);
Vector operator *(int k, Vector v) = v * k;
```

`a = (1, 2)`、`b = (3, 4)` に相当するベクトルなら、`2 * a + b * 3` は (11, 16) になります。左右を入れ替えた乗算にはそれぞれ定義が必要です。[候補の選択規則](docs/language.md#オーバーロードと部分適用)も参照してください。

### 効果を表示する

```sh
python3 unifer.py --effects examples/effects.uf
```

```text
divide {DivisionByZero}
checked {}
main {Console}
```

`--effects` はプログラムを実行せず、各関数・メソッド・コンストラクタの本体から伝播し得る効果を表示します。通常実行と `--check` でも宣言した上限を検査します。上限を省略すると推論だけを行います。

`--explain-effects` では、外へ伝わる効果と `try` が処理する失敗（`caught`）を分け、それぞれの種類ごとに代表的な経路を 1 本示します。呼び出し側から発生元の順に、ファイル、行、列を表示します。複数の候補があるときは最短の経路を優先します。実際に通る分岐や実行回数は確定しません。

効果の表示だけを指定した場合、定数の初期化を省略し、通信ホストの設定も要求しません。初期化やホストの要件を含む検査には `--check` を使用してください。例として `python3 unifer.py --explain-effects examples/tasks.uf` では、`spawn` による Network と、`try await` で処理する NetworkError、PermissionDenied を別々に確認できます。

- divide は除数が 0 かもしれません。checked は入口で非ゼロを要求するため本体の失敗はありません。証明できない事前条件の責任は呼び出し側に残ります。
- main は try で失敗を捕捉します。println による Console は消えません。`where {Failure}` でも出力は許されません。
- [効果検査](effects.py)は局所的に効果を集め、相互再帰を含む呼び出し先の結果を集合が変化しなくなるまで伝播します。単純な非ゼロ条件、既定引数の省略、部分適用、ラムダ、直接渡されたコールバックの effectOf、継承した上限を扱います。

三項演算子や match で同じ型の関数を選ぶ場合、特定できた呼び出し候補の効果を合算します。関数の選択だけでは各候補の本体を実行しません。

初版では分岐の到達性や事後条件の成立を一般には証明しません。安全な式でも検査が残ることがあります。UnknownCall は呼び出し先を特定できなかった印で、明示した効果上限のもとでは拒否します。複雑な関数値の受け渡し、多段の高階関数、未実装の言語機能を含むプログラムについては完全な推論を保証しません。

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

[クラスの実行処理](objects.py)はプライマリコンストラクタ、単一継承、親の初期化、override と super、private と protected のアクセス検査に対応します。直接のメソッド呼び出しは実行前にも検査します。override の戻り値は同じ型か、クラス型ならその派生型を指定できます。with は更新全体をまとめて親子の不変条件を検査します。Self の具体型維持と事前・事後条件は実行時に確認します。

[overloads.uf](examples/overloads.uf) では、初期値を省略できるカウンターを使って、オーバーロードと override の関係を示します。`Counter a = new DoubleCounter(10);` に対して `a.add(3)` を呼ぶと、型検査で `Counter.add(int)` が選ばれ、実行時には `DoubleCounter.add(int)` が呼ばれます。もう一方の `add(Counter)` は親の実装を継承します。

通常のコンストラクタは public で複数宣言できます。[construction.uf](examples/construction.uf) では、引数を省略したときの処理を `this(...)` による委譲でまとめています。

```unifer
class Player(public String name, public int maxHp) {
    public Player(String name) {
        this(name, 100);
    }
}
```

`Player hero = new("Knight");` は `new Player("Knight", 100)` と同じ値を生成します。型付きの変数やフィールドの初期値、関数の返却式、呼び出し引数などで、期待されるクラスが決まれば型名を省略できます。`auto` で受けるときは `auto hero = new Player("Knight");` と書きます。

[arguments.uf](examples/arguments.uf) では `show(Player)` と `show(Score)` に対し、`show(new("Knight"))` は文字列を受け取れる Player を、`show(new(42))` は整数を受け取れる Score を生成します。どちらのクラスでも構築できて呼び先が同順位なら、`show(new Score(42))` のようにクラス名を明記します。[型推論の規則](docs/forms.md#呼び出し引数の-new)も参照してください。

プライマリコンストラクタがある場合、ほかのコンストラクタは最終的にそこへ委譲します。委譲する本体には `this(...);` だけを書きます。プライマリコンストラクタがない場合は、初期値のない自クラスのフィールドを `this.field` への代入で一度ずつ設定することもできます。親への引数は extends で指定します。派生型の契約に関する静的な証明は未対応です。

### インターフェースと抽象クラス

`python3 unifer.py examples/dispatch.uf` は `[Award]` と `42` を順に出力します。[サンプル](examples/dispatch.uf)では 1 つの Award を Named と Scored の両方として扱います。Scored の doubled はデフォルト実装で、呼び出し先の score は抽象クラス Entry が実装します。最終的な点数は Award の points から得ます。

```java
interface Scored {
    int score() where {};
    int doubled() = score() * 2;
}

sealed abstract class Entry<T>(protected T value) implements Scored permits Award {
    public abstract int points() where {};
    public override int score() = points();
}

class Award(int n) extends Entry<int>(n) {
    public override int points() = value;
}
```

クラスの継承は単一です。implements で複数のインターフェースを列挙できます。型引数は継承関係に沿って置き換えられます。sealed の直後に続くクラスまたはインターフェースは、permits に記載した型だけが直接継承・実装できます。[宣言と衝突解決の規則](docs/forms.md)も参照してください。

### ジェネリッククラスと列挙型

[標準ライブラリ](stdlib/core.uf) の `Option<T>` と `Result<T, E>` は起動時に読み込まれます。`Some`、`None`、`Ok`、`Err` は通常の列挙型のケースです。独自の enum を定義するときは、この 4 つと異なるケース名を使います。

```java
Option<rat> divide(int x, int y) {
    Result<rat, Failure> result = try (x / y);
    return match (result) {
        Ok(value) => Some(value),
        Err(_) => None
    };
}
```

`python3 unifer.py examples/containers.uf` は `3.5`、`0`、`3.5` を順に出力します。最初の箱は 7 / 2 の結果を保持します。7 / 0 の失敗を None に変換した後、新しい箱だけが代替値 0 を返します。

- `new Box(42)` はコンストラクタの引数から `Box<int>` を推論します。`new Box<Option<rat>>(None)` のように型引数を明示することもできます。型引数はフィールド、メソッド、with、match の束縛に反映されます。
- `Some(3)` は `Option<int>` です。None や Err のようにケースの値だけで型が決まらない場合は、`Option<int> x = None;` や `Err<int, String>("error")` のように指定できます。
- `orElse` は Some と Ok では中の値、None と Err では引数を返します。引数は先に評価されます。
- `try` が返す失敗をまとめて扱うときは、`Result<T, Failure>` に代入するか、`Err(e)` または `Err(_)` で受け取れます。個別に処理するときは `auto` または失敗型を列挙した型注釈を使います。

### enum と match の実行範囲

`python3 unifer.py examples/delivery.uf` は pending と UF-42 を順に出力します。引数のないケースは値、データ付きケースは構築関数です。単純な束縛、破棄記号、ガード、既定の枝に対応し、選択した枝だけを評価します。ケース名はファイル内で一意にします。`Err(MathError)` のような失敗型の照合に対応します。一般の入れ子パターンとリテラルによる分解は未対応です。

対象の列挙型を推論できる match では、main の前に分岐の網羅性を調べます。それ以外の match では対象値を評価した時点で検査します。ガード付きの枝だけでは、そのケース全体を処理したことにはなりません。

## 最小のプログラム


```text
rat mean(int a, int b) where {} = (a + b) / 2;

void main() {
    println(mean(1, 2) === 1.5r);
}
```

整数の除算と r 付きの十進小数リテラルはどちらも正確な有理数です。上の比較は型も値も一致するため、期待する出力は `true` です。画面への出力は main が担当します。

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
| [shop/main.uf](examples/shop/main.uf) | 名前空間、ローカル依存、ロック、標準モジュール |
| [wordcount.uf](examples/wordcount.uf) | Map、Set、UTF-8 の読み書き、文字列の分割と連結 |
| [status.uf](examples/status.uf) | ドキュメントコメント・文字列補間・整数範囲・名前付き引数・定数 |
| [generics.uf](examples/generics.uf) | 型引数の推論・明示指定、ラムダ、部分適用、effectOf |
| [dispatch.uf](examples/dispatch.uf) | デフォルト実装、抽象クラス、sealed、型引数を伴う継承 |
| [locals.uf](examples/locals.uf) | 型の別名・ローカル関数・ブロックラムダ・typeOf |
| [arguments.uf](examples/arguments.uf) | 呼び出し引数の new・入れ子の構築・型引数の推論 |
| [construction.uf](examples/construction.uf) | コンストラクタの委譲・型を省略した new |
| [overloads.uf](examples/overloads.uf) | コンストラクタの選択・継承とオーバーロード・super |
| [vectors.uf](examples/vectors.uf) | ベクトルの加算・左右のスカラー倍・同名関数の選択 |
| [sequence.uf](examples/sequence.uf) | 配列の分割、累積値、先頭部分の抽出、添字付き変換 |
| [arrays.uf](examples/arrays.uf) | map・filter・fold、関数合成、配列と引数の展開 |
| [containers.uf](examples/containers.uf) | ジェネリッククラス・Option・Result・match |
| [numbers.uf](examples/numbers.uf) | 正確な有理数とユークリッド除法 |
| [tuples.uf](examples/tuples.uf) | 複数戻り値・名前付きタプル・分解 |
| [constraints.uf](examples/constraints.uf) | 範囲の検査・非ゼロ整数・失敗の捕捉 |
| [player.uf](examples/player.uf) | 条件を維持した更新と旧状態の保持 |
| [battle.uf](examples/battle.uf) | 騎士と魔獣の決闘・継承・同じ状態からの分岐（[判定例](tests/cases.md)） |
| [effects.uf](examples/effects.uf) | 関数値、部分適用、失敗の捕捉 |
| [delivery.uf](examples/delivery.uf) | データ付き列挙型と網羅的な分岐 |
| [tasks.uf](examples/tasks.uf) | 非同期処理とホストの提供能力 |

examples 直下の各 .uf は独立したプログラムです。標準ライブラリの名前や非同期構文には暫定表記を含みます。
