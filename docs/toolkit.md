# データ構造、数値計算と実行ツール

## キューを更新する

```unifer
import "std:structures";
use structures.Queue;

void main() {
    auto jobs = new Queue<String>().enqueue("save").enqueue("print");
    auto (next, rest) = jobs.dequeue();
    println(next); Some(save)
    println(rest.size()); 1
    println(jobs.size()); 2
}
```

どのクラスも不変です。追加は新しい値を返し、取り出しは `(Option<T>, 残りの構造)` を返します。空なら先頭の値は `None` で、残りも空です。`size()`、`isEmpty()`、`toArray()` は共通で、配列は取り出す順に並びます。Deque は前から並べます。

| 型 | 追加 | 取り出し | 値の参照 |
|---|---|---|---|
| `Queue<T>` | enqueue(x) | dequeue() | peek() |
| `Stack<T>` | push(x) | pop() | peek() |
| `Deque<T>` | pushFront(x), pushBack(x) | popFront(), popBack() | front(), back() |
| `PriorityQueue<T>` | enqueue(x, priority) | dequeue() | peek() |

優先度は int で、小さい値を優先します。同順位なら先に追加したものを取り出します。実装は配列ベースで、更新には要素数に比例するコピーが発生し得ます。優先度付きキューは読み出すときに安定ソートするため、最悪で O(n log n) 時間を要します。

## 統計と線形代数

`import "std:stats";` で使える関数は `Array<rat>` を受け取ります。空配列の結果はすべて `None` です。

| 呼び出し | 結果 | 定義 |
|---|---|---|
| `stats.median([4, 1, 2, 3])` | `Some(2.5)` | 昇順の中央。偶数個なら中央 2 値の平均 |
| `stats.variance([1, 1, 2])` | `Some(2/9)` | 平均からの差の二乗和を要素数で割った母分散 |
| `stats.stddev([1, 3])` | `Some(1)` | 母分散の平方根。結果の型は `Option<real>` |

中央値と母分散の型は `Option<rat>` です。`std:linear` でも成分はすべて rat で、演算途中の分数を保持します。

```unifer
import "std:linear";
use linear.{Complex, Matrix, Vector};

void main() {
    auto z = new Complex(2, 3);
    println((z * z.conjugate()).re); 13
    auto a = new Matrix([[1, 2, 3], [4, 5, 6]]);
    println((a * a.transpose()).rows); [[14, 32], [32, 77]]
    println(new Vector([1, 2]).dot(new Vector([3, 4]))); 11
}
```

- Complex は re、im、共役 conjugate()、絶対値の二乗 normSquared() と加減乗算を備えます。
- Vector は values、size()、scale(k)、dot(b) と加算を備えます。内積と加算は同じ次元のベクトルを受け取ります。
- Matrix は行優先で、rows、width()、height()、transpose() と行列積を備えます。行・列とも 1 以上で、行ごとに列数が異なる場合は InvariantViolation になります。行列積の内側の次元やベクトルの次元が合わない場合は PreconditionViolation になります。

## 日時と期間

```unifer
auto t = new DateTime(new Date(2024, 2, 28), new Time(23, 59, 59));
auto u = t.plus(new Duration(1));
println(u.date()); 2024-02-29
println(t.until(u).seconds()); 1
```

- Date は年、月、日の順で作ります。year()、month()、day()、plusDays(n)、daysUntil(end) を使えます。年は 1 から 9999 です。
- Time は 24 時間制で、hour()、minute()、second() を使えます。DateTime は UTC の秒単位で、date()、time()、plus(duration)、until(end) を提供します。現在時刻を返す `utcNow()` には Clock 効果があります。
- Duration は符号付きの整数秒で作ります。seconds() は期間全体を秒に直し、plus(other) は 2 つの期間を加算します。存在しない日付、時刻や表現範囲を超える演算は DomainError になります。

## パスと一覧の許可

Path は `/` 区切りのパスを扱います。`new Path("src").join("main.uf")` の name() は `main.uf`、extension() は `.uf`、parent() は `src` を表す Path です。join に絶対パスを渡すとそのパスが起点になります。これらの操作はファイルを開きません。

```unifer
void main() {
    auto p = new Path("data");
    println(p.exists());
    println(p.list());
}
```

この例を `paths.uf` に保存し、`python3 unifer.py --allow-list data paths.uf` で実行します。ソースでは許可した対象の末尾の名前を使います。

- `list()` はディレクトリ直下の名前だけを昇順で `Result<Array<String>, String>` に返します。再帰的な列挙や子の読み取り権限は含みません。
- `exists()` は `--allow-list` のディレクトリと `--allow-read` のファイルだけが対象です。許可した対象が存在しなければ `Ok(false)`、未許可なら `Err(PermissionDenied)`、別の対象で同名の許可が重なった場合は `Err(AmbiguousName)` です。
- 両操作には FileRead 効果があります。対象自体がシンボリックリンクの場合は拒否します。信頼できるディレクトリを指定してください。

## テストとベンチマーク

```unifer
void test_word() {
    assert("a12".matches("[a-z][0-9]+"));
    assertEqual("007", "7".padStart(3, "0"));
}

void bench_word() {
    _ = "7".padStart(3, "0");
}
```

`--test` は入力ファイル内の引数なし、型パラメーターなしの `void test_*()` を実行します。`assert` は bool、`assertEqual` は `==` と同じ構造的等価性を使います。失敗は AssertionError です。失敗したテストの位置を出力して次に進み、失敗あり、対象なし、または該当名の宣言が不正な場合は非ゼロで終了します。main は実行しません。

`--bench N` は同様に `bench_*` を実行します。戻り値は任意で、各関数を 1 回ウォームアップした後、N 回の平均経過時間を ns/op で表示します。計測にはインタプリタの関数呼び出しを含みます。コンパイル時間は除きます。外部への書き込みを含めるとウォームアップでも実行される点に注意してください。

新しいモジュール、正規表現、日時、Path、テスト機能の動作対象は Python 製インタプリタです。Web 出力には文字列のパディング、繰り返し、部分置換も使えます。
