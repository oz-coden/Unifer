# where による制約

設計草案。宣言の近くに、値が満たす条件を書きます。フィールドの条件はクラスの不変条件、関数の条件は呼び出し前後の契約になります。

```text
class Gauge {
    private int maxHp = 100;
    private int hp = 10 where 0 <= hp <= maxHp;

    public Gauge resize(int limit) =
        this.with(maxHp: limit);
}
```

この宣言は、hp の初期値を 10 としてクラスに `where 0 <= hp <= maxHp;` を置くのと同義です。resize(5) は hp を変更していなくても失敗します。

## 宣言と検査時点

| 対象 | 例 | 検査する時点 |
|---|---|---|
| フィールド | `private int hp where hp >= 0;` | 初期化または with で全フィールドを設定した後 |
| ローカル変数 | `int n = count() where n > 0;` | 初期値の評価と型変換の後、束縛を公開する前 |
| 引数 | `rat divide(int a, int b) where b != 0 = a / b;` | 全引数が揃った後、本体の実行前 |
| 戻り値 | `int abs(int x) where return >= 0 = x < 0 ? -x : x;` | 正常な戻り値が決まり、呼び手へ返す前 |
| 独立型 | `distinct type Probability = rat where 0 <= value <= 1;` | 基底型から値を構築するとき |
| 型引数 | `where T: Comparable<T>` | コンパイル時に型の適合性を検査 |

フィールドは初期値の有無を問わず制約を持てます。全フィールドの where とクラス本体に置く独立した where をすべて満たす必要があります。with は変更を一括適用し、実行時の具体型まで検証します。検査前の候補を外部に渡すことはできません。失敗しても旧値は有効です。

## 初期値と制約の記述順

クラスのフィールドと制約は、コンストラクタの実行前に宣言全体から収集します。クラス全体の値条件は、本体のフィールド宣言に続けて書きます。クラス名や型引数の直後にインスタンスの値条件は書きません。クラス本体に置く独立した where はクラス内の宣言であり、その位置で実行する文ではありません。

```text
class Meter {
    private int maxHp;
    private int hp = 100;
    where 0 <= hp <= maxHp;

    public Meter(int limit) {
        this.maxHp = limit;
    }
}
```

初期値とコンストラクタによる設定がすべて完了してから、継承分を含む制約を検査します。上の where を hp の宣言に付けても同じです。制約の位置を変えても、初期化式の評価順や未初期化フィールドの読み取り規則は変わりません。

- `new Meter(100)` は成功します。
- `try new Meter(50)` は InvariantViolation を含む Err になります。未検証のオブジェクトは呼び手に渡りません。

### 既存の束縛に条件を加える場合

```text
int x = readInt();
int positiveX = x where positiveX > 0;
```

初期値の後でも、同じ宣言内なら where を書けます。上では x を一度読み、条件が成立した場合だけ positiveX が利用可能になります。失敗すると ConstraintViolation が発生します。元の x の制約は変わりません。

```text
int x = readInt();
where x > 0;  ;; コンパイルエラー
```

関数内では、宣言を閉じた後に独立した where 文を置くことはできません。既存の値が条件を満たしていても同じです。

## 関数の入口と出口

[clamp](../examples/constraints.uf) は x を指定した範囲に収めます。この例では Comparable<T> が提供する比較は全順序を定め、外部効果も失敗もない（`where effect {}`）と仮定します。

```text
T clamp<T>(T x, T low, T high)
    where T: Comparable<T>
    where pure
    where low <= high
    where low <= return <= high
    = x < low ? low : (x > high ? high : x);
```

`clamp(15, 0, 10)` では T は int です。コンパイル時に型と純粋性を確認します。入口で 0 <= 10 が成立し、本体が 10 を選び、出口で 0 <= 10 <= 10 が成立するので 10 を返します。`clamp(5, 10, 0)` は入口で失敗します。

- where は複数回書けます。関数では型制約、[効果の上限](forms.md)、事前条件、事後条件の順に並べます。
- 値条件のうち、戻り値を指す return を参照する節全体が事後条件です。入口で保証したい条件は別の節に書きます。void に return は使えません。
- 関数の where 内で `return` は正常終了時の戻り値を指し、制御を移しません。本体の `return 式;` は従来どおり値を返す文です。`result` は通常の識別子です。`value` は独立型の制約内で基底値を指します。
- 引数、初期値、戻り値の式は一度だけ評価します。制約は束縛済みの値を読みます。部分適用では固定引数を生成時に評価し、事前条件は実際の呼び出し時に検査します。
- 式本体と明示的な return に同じ出口検査を適用します。失敗で抜けた場合は事後条件を実行しません。検査で先行する外部効果が取り消されることはありません。

次の例では `result` は引数なので、最初の値条件は入口で検査します。次の条件は戻り値と引数を出口で比較します。

```text
int doubleScore(int result)
    where pure
    where result >= 0
    where return == result * 2
{
    return result * 2;
}
```

## 独立型で検査を再利用する

```text
distinct type NonZeroInt = int where value != 0;
rat reciprocal(NonZeroInt n) where pure = 1 / int(n);
```

NonZeroInt(0) は構築に失敗します。構築済みの値はそのまま渡せます。int(n) は基底値を明示的に取り出す変換です。無検査で逆方向に変換することはできません。型エイリアス type に追加の値条件は付けません。

## 失敗と推論

値条件は bool 型で、外部効果と未処理の Failure を持たない式に限ります。最初の不成立で検査を終了します。条件式の型違反とジェネリクスの制約違反はコンパイルエラーです。

実行時に値条件が偽なら Failure を発生させます。フィールドには既存の InvariantViolation を使い、それ以外には暫定的に ConstraintViolation を使います。通常の式では定数でも try で捕捉できます。必須定数の評価失敗はコンパイルエラーです。

pure はこの失敗を許します。効果の上限が空なら、検査の成功を静的に保証するか失敗を処理する必要があります。除数の非ゼロが分かればその除算の DivisionByZero を除外できますが、入口での制約違反の可能性は別に残ります。

## 未確定の境界

- 値の証明に使える規則と、処理系間で共通に保証する推論範囲。現時点では任意の代数的な同値証明を要求しません。
- override での契約の継承方法。親を通して許される入力を子が拒否することや、親の事後条件を破ることは避ける必要があります。
- 戻り値の検査が残る再帰と tailrec の両立条件。検査を消すために失敗の観測結果を変えることはできません。
