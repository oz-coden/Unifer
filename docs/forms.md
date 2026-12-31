# 構築・効果・列挙型

仕様草案。コンストラクタの部分適用は暫定表記です。

## new と部分適用

```text
auto a = new Player(100);
Player b = new(100);
auto makePlayer = new Player(_);
auto c = makePlayer(100);
```

最初の2行は同じ生成操作を指定します。2行目では期待型からクラスを解決します。3行目は `(int hp) => new Player(hp)` と同じ関数値です。コンストラクタが複数ある場合は、候補を一意に決めるために期待する関数型が必要になることがあります。

通常のメソッドに対する `p.damage(10)` と `damage(p, 10)` の変換は、すでに存在する値 p を第1引数に渡します。生成前のインスタンスに対する呼び出しではこの変換を使えません。new は生成を指定する構文なので、`Player(new, 100)` のように引数へ渡すことはできません。

部分適用で固定した引数は関数を作る時点で評価します。インスタンスの生成、初期化と不変条件の検査は呼び出すたびに行い、その失敗は呼び出し側に伝播します。型変換の int(x) や列挙型のケース構築には new を要求しません。

型を指定した束縛、フィールドの初期化、返却式、既定引数、`with` の更新値、呼び出し引数に直接 `new(...)` を書けます。`auto x = new(3);` のように期待されるクラスが分からない場合や、コンストラクタを部分適用する場合はクラス名を明記します。

### 呼び出し引数の new

関数、メソッド、コンストラクタの仮引数が生成するクラスを指定します。名前付き引数は名前で対応付け、入れ子の構築にも同じ規則を適用します。[実行例](../examples/arguments.uf) の `line(new(player: new("Mage"), score: new(75)))` は Entry、Player、Score の型名を省略しています。

オーバーロードごとに、その型のコンストラクタを一意に選べるか検査します。構築できない候補は除外し、構築できる候補ではその位置を完全一致として扱います。内側の型変換の数で異なるクラスの優劣は決めません。ほかの引数と既定値まで比較しても同順位なら、型名の明記が必要です。候補の検査では式を実行しません。呼び先を決めてから、実行時に各式を記述順に一度ずつ評価します。

型引数は明示指定と通常の引数から先に決めます。たとえば `T unbox<T>(Box<T> b)` では、仮引数にある Box と `new(3)` の整数から T を int と推論できます。`T identity<T>(T x)` に対する `identity(new(3))` ではクラスそのものが不明なので、`identity(new Box(3))` のように指定します。抽象クラスやインターフェースから実装クラスを自動選択することはありません。

## Self とプライマリコンストラクタ

```text
class Fighter(private int maxHp, private int power) {
    private int hp = maxHp where 0 <= hp <= maxHp;
    where power > 0;

    public Self heal(int amount = 20)
        where hp > 0
        where amount >= 0
        = this.with(hp: min(maxHp, hp + amount));
}

class Knight(int limit = 30, int strength = 12) extends Fighter(limit, strength) {}
```

クラス名の後の引数リストがプライマリコンストラクタです。アクセス修飾子を付けた引数だけが同名のフィールドになります。修飾子のない limit と strength は初期化用の引数です。この草案では生成は public とし、通常のコンストラクタと同様に new で呼びます。

引数を確定し、基底クラスから順に、各クラスの引数由来のフィールド、次に本体の初期値を宣言順に設定します。全体の初期化が終わってから不変条件を検査します。with は指定した値だけを更新し、初期化式やコンストラクタを再実行しません。

### 同じクラスのコンストラクタへの委譲

[構築例](../examples/construction.uf) の `Player()` は `this("Guest");` で `Player(String)` に委譲し、さらに `this(name, 100);` でプライマリコンストラクタに委譲します。委譲元では引数の既定値と事前条件を処理した後、委譲先に渡す式を左から一度ずつ評価します。委譲先にも通常のオーバーロード規則を適用します。委譲先の事前条件や引数式の効果も呼び出しに伝播します。

委譲するコンストラクタの本体は `this(...);` 一文に限ります。未初期化の `this` を値として渡すこと、引数に穴を残すこと、直接または間接に自身へ委譲することはできません。親の初期化、フィールドの設定、構築後の不変条件の検査は委譲の段数によらず一度ずつ実行します。

### Self

インスタンスメソッドの戻り値型 Self は呼び出し側で受け手の静的型になります。実装は派生型でも受け手の具体型を維持する必要があります。this と this.with(...) はこの条件を満たします。継承可能な Fighter の実装で new Fighter(...) を返すと、Knight に対してこの保証を守れないので拒否します。override でも保証を維持します。初期仕様での Self の使用位置はインスタンスメソッドの直接の戻り値型に限ります。

```text
Knight k = new Knight();
Knight a = k.heal();
Fighter base = k;
auto b = base.heal(5);  静的型は Fighter、具体型は Knight
```

## インターフェースと抽象クラス

[実行例](../examples/dispatch.uf)では Scored と Named に共通の振る舞いを定義し、Entry と Award で実装を分担します。

- interface のメンバーは public メソッドに限ります。宣言をセミコロンで終えると実装が必要なメソッドになり、式またはブロックを書くとデフォルト実装になります。試作版のインターフェースには親型を指定できません。
- abstract class はフィールドとコンストラクタを持てます。実装を子に委ねるメソッドには abstract を付け、本体を省略します。インターフェースと抽象クラスは直接生成できません。具体クラスには未実装のメソッドを残せません。
- クラスは extends で 1 個の親クラス、implements で複数のインターフェースを指定できます。メソッドの形が一致するだけでは代入できません。例えば `class A extends Box<int>(3) {}` の親の型は `Box<int>` です。親の型引数はフィールド、メソッドの引数と戻り値、代入先の検査に使います。
- 実装済みメソッドを置き換えるときは override が必要です。抽象メソッドの実装では省略できます。複数の継承元から同名メソッドが来る場合はクラス側で明示的に実装し、すべての宣言との整合性を検査します。試作版では仮引数の名前・型・既定式を一致させます。
- 明示された効果上限と契約は各実装に引き継がれます。呼び出し側では静的な受け手の型から到達可能な実装の効果を合算します。実装がなく上限も不明な抽象メソッドの呼び出しは UnknownCall として扱います。
- 試作版では sealed に permits の一覧を必須とします。制限されるのは直接の派生先です。ファイルでは列挙した名前の宣言と継承関係を確認します。REPL では後続の入力で派生先を宣言できます。sealed の派生型を使った match の網羅性検査は未対応です。

## デフォルト引数

関数、メソッド、コンストラクタの末尾の連続した引数に既定式を指定できます。式は先行する引数を参照できます。呼び出しごとに明示引数を左から評価し、省略した引数だけを宣言順に一度ずつ補い、その後に事前条件を検査します。既定式で発生する効果は、省略した呼び出し式にだけ計上します。override は親の既定式を引き継ぎ、置き換えません。

```text
int scale(int x, int factor = 2) = x * factor;
auto twice = scale(_);       twice(3) は 6
auto timesThree = scale(3, _); timesThree(4) は 12
```

省略は既定式を選び、明示した _ は関数値の引数を残します。部分適用では固定引数だけを生成時に評価し、既定式は呼び出しまで実行しません。既定式の効果も生成時には発生しません。

オーバーロードは明示引数の型の適合度を優先し、同等なら補う引数が少ない候補を優先します。それでも同順位なら曖昧な呼び出しを拒否します。既定値だけを変えた同一シグネチャは宣言できません。

## 名前付き引数

関数、メソッド、コンストラクタに `new Knight(strength: 20)` のように指定できます。limit は既定値 30 です。位置引数は名前付き引数より前に置きます。未知の名前、同じ引数の二重指定、必須引数の欠落を拒否します。引数名だけでオーバーロードを新設できません。

明示した式は記述順に一度ずつ評価し、名前に従って対応付けてから既定式を宣言順に補います。`scale(factor: 3, x: _)` は x を後で受け取る部分適用です。with のフィールド更新にはコンストラクタの既定値を適用しません。

## where による効果の上限

```text
rat divide(int x, int y) where {DivisionByZero} = x / y;
rat ratio(int x, int y) where {} where y != 0 = x / y;
int identity(int x) where {} = x;
```

関数ごとに一つの集合を指定できます。集合は許容する効果の上限で、列挙した各効果の下位型も許可します。省略時は実装から推論します。実装のない抽象宣言で省略すると上限を課しません。効果はオーバーロードの選択に使いません。

| 指定 | 許容範囲 |
|---|---|
| `where {}` | 事前条件を満たす入力に対して外部効果も未処理の失敗も許さない。停止は保証しない |
| `where {DivisionByZero}` | ゼロ除算とその派生 |
| `where {MathError}` | 数学的な失敗全般 |
| `where {Failure}` | 失敗全般。外部効果は禁止 |
| `where {FileRead, SystemError}` | ファイル読み取りとシステム上の失敗。書き込みは禁止 |

| 上位分類 | 下位分類の例 |
|---|---|
| Effect | Failure、SideEffect |
| Failure | MathError、SystemError、ContractError、FormatError、IndexOutOfBounds |
| MathError | DivisionByZero、Overflow、DomainError |
| SystemError | FileNotFound、PermissionDenied、NetworkError |
| ContractError | AssertionError、PreconditionViolation、PostconditionViolation、InvariantViolation、ConstraintViolation |
| SideEffect | IO、Network、Random、Clock、Npm |
| IO | FileRead、FileWrite、Console |

FileRead は読み取りそのもの、FileNotFound は読み取りが失敗する可能性を表します。try で失敗を捕捉しても FileRead は残ります。SystemError は言語が報告できる失敗を扱います。

divide はゼロ除算を自身の効果に含めます。ratio は入口で除数の非ゼロを確認するため、本体にゼロ除算は残りません。代わりに呼び出し式の側で事前条件を満たすか、違反を処理するか、違反の伝播を許す必要があります。[契約とデバッグ検査](where.md)も参照してください。

## enum と match

```text
enum Direction { North, South, East, West }
enum Option<T> { Some(T value), None }
enum Result<T, E> { Ok(T value), Err(E error) }
```

Option と Result は[標準ライブラリ](../stdlib/core.uf)で宣言します。各 enum は閉じた基底型、各ケースはその派生型に相当します。型の外からケースは追加できません。内部のメモリ配置は規定しません。

引数のないケースは値として、データ付きケースは構築関数として使えます。match はケースと公開されたデータを分解します。ガードの付いた枝だけでは、そのケースのすべての値を処理したことにはなりません。ケースを追加すると既存の match の網羅性を再検査します。

[配送状態の例](../examples/delivery.uf)では、Pending は値、Sent と Failed は文字列を一つ受け取るケースです。同じ文字列を持っていてもケースが異なれば別の値になります。
