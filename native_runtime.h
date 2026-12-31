/* Unifer C99 value runtime. Functions borrow arguments and return one owned
 * reference. Only unpublished builders may change an aggregate's contents. */
#include <limits.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <gmp.h>

typedef struct Value *V;
typedef V (*Fn)(unsigned, V const *);
enum Kind { INT, RAT, BOOL, TEXT, ARRAY, TUPLE, OBJECT, RANGE, NONE, SOME, OK, ERR };
struct Value {
    enum Kind kind;
    size_t refs, n, cap;
    unsigned id;
    const char *name;
    V *items;
    char *bytes;
    mpq_t q;
};
static const char *fault;
#ifdef UNIFER_CHECK_VALUES
static size_t live_values;
#endif

static void fatal(const char *s) {
    fprintf(stderr, "%s\n", s);
    exit(1);
}
static V fail(const char *s) { fault = s; return NULL; }
static void *memory(void *old, size_t count, size_t size) {
    if (count > SIZE_MAX / size) fatal("OutOfMemory");
    void *p = realloc(old, (count ? count : 1) * size);
    if (!p) fatal("OutOfMemory");
    return p;
}
static V fresh(enum Kind k) {
#ifdef UNIFER_CHECK_VALUES
    live_values++;
#endif
    V v = memory(NULL, 1, sizeof *v);
    *v = (struct Value){.refs = 1, .kind = k};
    if (k == INT || k == RAT) mpq_init(v->q);
    return v;
}
static V retain(V x) {
    if (x && ++x->refs == 0) fatal("Overflow");
    return x;
}
static void release(V x) {
    if (!x || --x->refs) return;
#ifdef UNIFER_CHECK_VALUES
    live_values--;
#endif
    if (x->kind == INT || x->kind == RAT) mpq_clear(x->q);
    if (x->items) for (size_t i = 0; i < x->n; i++) release(x->items[i]);
    free(x->items);
    free(x->bytes);
    free(x);
}
static inline void store(V *dst, V owned) {
    release(*dst);
    *dst = owned;
}
static inline void reserve(V v, size_t by) {
    if (by > SIZE_MAX - v->n) fatal("OutOfMemory");
    size_t need = v->n + by;
    if (need <= v->cap) return;
    v->cap = need < 4 ? 8 : need < SIZE_MAX/2 ? 2*need : need;
    if (v->kind == TEXT) v->bytes = memory(v->bytes, v->cap, 1);
    else v->items = memory(v->items, v->cap, sizeof(V));
}
static inline void push(V dst, V item) {
    reserve(dst, 1);
    dst->items[dst->n++] = retain(item);
}
static inline void extend(V dst, V src, size_t lo, size_t hi) {
    for (size_t i = lo; i < hi; i++) push(dst, src->items[i]);
}
static inline V group(enum Kind k, unsigned id, const char *name, size_t n, V const *items) {
    V v = fresh(k);
    v->id = id;
    v->name = name;
    for (size_t i = 0; i < n; i++) push(v, items[i]);
    return v;
}
static inline V wrap(enum Kind k, V owned) {
    V v = group(k, 0, NULL, 1, &owned);
    release(owned);
    return v;
}
static inline V field(V a, size_t i) {
    if (!a->items || i >= a->n) fatal("InvalidField");
    return retain(a->items[i]);
}
static inline V boolean(int b) { V x = fresh(BOOL); x->id = !!b; return x; }
static inline V integer(long i) {
    V x = fresh(INT);
    mpq_set_si(x->q, i, 1);
    return x;
}
static inline V number(enum Kind k, const char *s) {
    V x = fresh(k);
    if (mpq_set_str(x->q, s, 10)) fatal("InvalidNumber");
    mpq_canonicalize(x->q);
    return x;
}
static inline V rational(V a) {
    V x = fresh(RAT);
    mpq_set(x->q, a->q);
    return x;
}
static inline void append(V v, const char *s, size_t n) {
    if (!n) return;
    reserve(v, n);
    memcpy(v->bytes + v->n, s, n);
    v->n += n;
}
static inline void literal(V v, const char *s) { append(v, s, strlen(s)); }
static inline V text(const char *s, size_t n) {
    V v = fresh(TEXT);
    append(v, s, n);
    return v;
}
static inline int compare(V a, V b) {
    if (a->kind == TEXT) {
        size_t n = a->n < b->n ? a->n : b->n;
        int c = n ? memcmp(a->bytes,b->bytes,n) : 0;
        return c ? c : (a->n > b->n) - (a->n < b->n);
    }
    return mpq_cmp(a->q,b->q);
}
static inline int equal(V a, V b, int strict) {
    if (a == b) return 1;
    if (a->kind != b->kind)
        return !strict && a->kind <= RAT && b->kind <= RAT && !compare(a,b);
    if (a->kind <= RAT || a->kind == TEXT) return !compare(a,b);
    if (a->id != b->id || a->n != b->n) return 0;
    for (size_t i = 0; i < a->n; i++)
        if (!equal(a->items[i], b->items[i], strict)) return 0;
    return 1;
}
#define NUM(a) mpq_numref((a)->q)
#define DEN(a) mpq_denref((a)->q)
enum Math { ADD, SUB, MUL, DIV, POW, QUOT, MOD, GCD, LCM };
static inline V mathop(enum Math op, enum Kind k, V a, V b) {
    if ((op == DIV || op == MOD || op == QUOT) && !mpq_sgn(b->q)) return fail("DivisionByZero");
    V x = fresh(k);
    switch (op) {
    case ADD: mpq_add(x->q,a->q,b->q); break;
    case SUB: mpq_sub(x->q,a->q,b->q); break;
    case MUL: mpq_mul(x->q,a->q,b->q); break;
    case DIV: mpq_div(x->q,a->q,b->q); break;
    case POW: {
        if (mpz_cmp_ui(DEN(b),1)) { release(x); return fail("DomainError"); }
        int inv = mpq_sgn(b->q) < 0;
        if (inv && !mpq_sgn(a->q)) { release(x); return fail("DivisionByZero"); }
        if (mpz_cmpabs_ui(NUM(b),ULONG_MAX) > 0) { release(x); return fail("Overflow"); }
        unsigned long n = mpz_get_ui(NUM(b));
        mpz_pow_ui(NUM(x),NUM(a),n);
        mpz_pow_ui(DEN(x),DEN(a),n);
        if (inv) mpq_inv(x->q,x->q);
        break;
    }
    case QUOT:
        if (mpq_sgn(b->q) > 0) mpz_fdiv_q(NUM(x),NUM(a),NUM(b));
        else mpz_cdiv_q(NUM(x),NUM(a),NUM(b));
        break;
    case MOD: mpz_mod(NUM(x),NUM(a),NUM(b)); break;
    case GCD: mpz_gcd(NUM(x),NUM(a),NUM(b)); break;
    case LCM: mpz_lcm(NUM(x),NUM(a),NUM(b)); break;
    }
    return x;
}
static inline V unary(V a, int absolute) {
    V x = fresh(a->kind);
    if (absolute) mpq_abs(x->q,a->q);
    else mpq_neg(x->q,a->q);
    return x;
}
static inline V factorial(V a) {
    if (mpq_sgn(a->q) < 0) return fail("DomainError");
    if (!mpz_fits_ulong_p(NUM(a))) return fail("Overflow");
    V x = integer(0);
    mpz_fac_ui(NUM(x),mpz_get_ui(NUM(a)));
    return x;
}
static void digits(V out, mpz_srcptr z) {
    char *s = mpz_get_str(NULL,10,z);
    literal(out,s);
    free(s);
}
static void show_number(V out, V a) {
    if (mpz_cmp_ui(DEN(a),1) == 0) { digits(out,NUM(a)); return; }
    mpz_t d, q, r;
    mpz_inits(d,q,r,NULL);
    mpz_set(d,DEN(a));
    while (mpz_divisible_ui_p(d,2)) mpz_divexact_ui(d,d,2);
    while (mpz_divisible_ui_p(d,5)) mpz_divexact_ui(d,d,5);
    if (mpz_cmp_ui(d,1)) {
        digits(out,NUM(a)); literal(out,"/"); digits(out,DEN(a));
    } else {
        if (mpq_sgn(a->q) < 0) literal(out,"-");
        mpz_abs(r,NUM(a));
        mpz_tdiv_qr(q,r,r,DEN(a));
        digits(out,q);
        literal(out,".");
        while (mpz_sgn(r)) {
            mpz_mul_ui(r,r,10);
            mpz_tdiv_qr(q,r,r,DEN(a));
            char c = (char)('0' + mpz_get_ui(q));
            append(out,&c,1);
        }
    }
    mpz_clears(d,q,r,NULL);
}
static void show(V out, V a, int quoted) {
    if (a->kind <= RAT) { show_number(out,a); return; }
    if (a->kind == BOOL) { literal(out,a->id ? "true" : "false"); return; }
    if (a->kind == NONE) { literal(out,"None"); return; }
    if (a->kind == TEXT) {
        if (!quoted) { append(out,a->bytes,a->n); return; }
        char quote = a->n && memchr(a->bytes,39,a->n) && !memchr(a->bytes,34,a->n) ? 34 : 39;
        append(out,&quote,1);
        for (size_t i = 0; i < a->n; i++) {
            unsigned char c = (unsigned char)a->bytes[i];
            if (c == '\n') literal(out,"\\n");
            else if (c == '\r') literal(out,"\\r");
            else if (c == '\t') literal(out,"\\t");
            else if (c < 32 || c == 127) {
                char s[5]; snprintf(s,sizeof s,"\\x%02x", (unsigned)c); literal(out,s);
            } else {
                if (c == quote || c == '\\') literal(out,"\\");
                append(out,a->bytes+i,1);
            }
        }
        append(out,&quote,1);
        return;
    }
    if (a->kind == RANGE) {
        literal(out,"range("); show(out,a->items[0],0); literal(out,", ");
        show(out,a->items[1],0); literal(out,")"); return;
    }
    if (a->kind == OBJECT) {
        if (!strncmp(a->name,"@distinct::",11)) { show(out,a->items[0],0); return; }
        const char *variant = strrchr(a->name,'$');
        if (!variant) {
            literal(out,"<"); append(out,a->name+1,strcspn(a->name+1,"<")); literal(out,">"); return;
        }
        literal(out,variant+1);
        if (!a->n) return;
    }
    if (a->kind == SOME) literal(out,"Some");
    if (a->kind == OK) literal(out,"Ok");
    if (a->kind == ERR) literal(out,"Err");
    literal(out,a->kind == ARRAY ? "[" : "(");
    for (size_t i = 0; i < a->n; i++) {
        if (i) literal(out,", ");
        show(out,a->items[i],a->kind == ARRAY);
    }
    literal(out,a->kind == ARRAY ? "]" : ")");
}
static inline V display(V x) { V s = fresh(TEXT); show(s,x,0); return s; }
static inline void print_value(V x) {
    V s = display(x);
    if (s->n) fwrite(s->bytes,1,s->n,stdout);
    putchar('\n');
    release(s);
}

/* Indices are arbitrary-precision signed integers until checked against n. */
static inline size_t position(V i, size_t n, int clamp) {
    if (mpz_sgn(NUM(i)) < 0) {
        if (mpz_cmpabs_ui(NUM(i),n) > 0) return clamp ? 0 : n;
        return n - mpz_get_ui(NUM(i));
    }
    return mpz_cmp_ui(NUM(i),n) >= 0 ? n : mpz_get_ui(NUM(i));
}
static inline size_t count_arg(V i, size_t n) {
    return mpq_sgn(i->q) < 0 ? 0 : position(i,n,1);
}
static inline V slice(V a, size_t lo, size_t hi) {
    V v = fresh(ARRAY);
    extend(v,a,lo,hi);
    return v;
}
static inline V chars(V s) {
    V a = fresh(ARRAY);
    for (size_t i = 0; i < s->n;) {
        size_t end = i + 1;
        while (end < s->n && ((unsigned char)s->bytes[end] & 192) == 128) end++;
        V c = text(s->bytes+i,end-i);
        push(a,c);
        release(c);
        i = end;
    }
    return a;
}
static inline V get_index(V x, V idx, int optional) {
    V a = x->kind == TEXT ? chars(x) : retain(x);
    size_t i = position(idx,a->n,0);
    V out = i < a->n ? field(a,i) : NULL;
    release(a);
    if (optional) return out ? wrap(SOME,out) : fresh(NONE);
    return out ? out : fail("IndexOutOfBounds");
}
static inline V updated(V a, V idx, V value, int many) {
    V out = slice(a,0,a->n);
    for (size_t j = 0; j < (many ? idx->n : 1); j++) {
        size_t i = position(many ? idx->items[j] : idx,a->n,0);
        if (i == a->n) { release(out); return fail("IndexOutOfBounds"); }
        store(&out->items[i], retain(value));
    }
    return out;
}
static inline V windows(V a, V size, V step, int full) {
    if (mpq_sgn(size->q) <= 0 || (step && mpq_sgn(step->q) <= 0)) return fail("DomainError");
    V out = fresh(ARRAY);
    size_t n = position(size,a->n+1,1);
    size_t by = step ? position(step,a->n+1,1) : 1;
    for (size_t i = 0; i < a->n; i += by) {
        if (full && n > a->n-i) break;
        V row = slice(a,i,n > a->n-i ? a->n : i+n);
        push(out,row); release(row);
    }
    return out;
}
static inline V pair(V a, V b) { return group(TUPLE,0,NULL,2,(V[]){a,b}); }
static inline V zip_values(V a, V b) {
    V out = fresh(ARRAY);
    for (size_t i = 0; i < a->n && i < b->n; i++) {
        V p = pair(a->items[i],b->items[i]);
        push(out,p); release(p);
    }
    return out;
}
static inline V unzip_values(V a) {
    V x = fresh(ARRAY), y = fresh(ARRAY);
    for (size_t i = 0; i < a->n; i++) {
        push(x,a->items[i]->items[0]); push(y,a->items[i]->items[1]);
    }
    V out = pair(x,y);
    release(x); release(y);
    return out;
}
static inline V parse_int(V s) {
    const char *ws = " \t\r\n\v\f";
    size_t i = 0, n = s->n;
    while (i < n && s->bytes[i] && strchr(ws,s->bytes[i])) i++;
    while (i < n && s->bytes[n-1] && strchr(ws,s->bytes[n-1])) n--;
    int minus = i < n && s->bytes[i] == '-';
    if (i < n && (minus || s->bytes[i] == '+')) i++;
    if (i == n) return fresh(NONE);
    V x = integer(0);
    for (; i < n; i++) {
        int d = s->bytes[i]-'0';
        if (d < 0 || d > 9) { release(x); return fresh(NONE); }
        mpz_mul_ui(NUM(x),NUM(x),10);
        mpz_add_ui(NUM(x),NUM(x),d);
    }
    if (minus) mpz_neg(NUM(x),NUM(x));
    return wrap(SOME,x);
}
enum Transform { MAP, INDEXED, FLAT, FILTER, FOLD, SCAN, ANY, ALL, COUNT, FIND,
                 PARTITION, TAKE_WHILE, DROP_WHILE, SORT_ASC, SORT_DESC };
static inline V transform(enum Transform op, Fn fn, unsigned depth, V a, V seed,
                          size_t n, V const *closed) {
    int seeded = op == SCAN || op == FOLD;
    int indexed = op == INDEXED;
    V args[128];
    size_t start = (seeded || indexed) ? 2 : 1;
    for (size_t i = 0; i < n; i++) args[start+i] = closed[i];
    V out = fresh(ARRAY), other = fresh(ARRAY), acc = retain(seed), result = NULL;
    size_t count = 0;
    if (op == SCAN) push(out,acc);
    for (size_t i = 0; i < a->n; i++) {
        V x = a->items[i];
        if (seeded) args[0] = acc;
        if (indexed) args[0] = integer((long)i);
        args[start-1] = x;
        V v = fn(depth+1,args);
        if (indexed) release(args[0]);
        if (fault) { release(v); goto done; }
        int yes = v->id != 0;
        int stop = 0;
        switch (op) {
        case MAP: case INDEXED: push(out,v); break;
        case FLAT: extend(out,v,0,v->n); break;
        case FILTER: if (yes) push(out,x); break;
        case FOLD: case SCAN:
            store(&acc,retain(v));
            if (op == SCAN) push(out,v);
            break;
        case ANY: case ALL: case FIND:
            if (yes != (op == ALL)) {
                result = op == FIND ? wrap(SOME,retain(x)) : boolean(yes);
                stop = 1;
            }
            break;
        case COUNT: count += yes; break;
        case PARTITION: push(yes ? out : other,x); break;
        case TAKE_WHILE: case DROP_WHILE:
            if (!yes) {
                if (op == DROP_WHILE) extend(out,a,i,a->n);
                stop = 1;
            } else if (op == TAKE_WHILE) push(out,x);
            break;
        case SORT_ASC: case SORT_DESC: {
            push(out,x); push(other,v);
            size_t j = i;
            while (j) {
                int c = compare(other->items[j-1],v);
                if (op == SORT_ASC ? c <= 0 : c >= 0) break;
                out->items[j] = out->items[j-1];
                other->items[j] = other->items[j-1];
                j--;
            }
            out->items[j] = x;
            other->items[j] = v;
            break;
        }
        }
        release(v);
        if (stop) break;
    }
    if (!result) switch (op) {
        case FOLD: result = retain(acc); break;
        case ANY: case ALL: result = boolean(op == ALL); break;
        case COUNT: result = integer((long)count); break;
        case FIND: result = fresh(NONE); break;
        case PARTITION: result = pair(out,other); break;
        default: result = retain(out);
    }
done:
    release(acc); release(other); release(out);
    return result;
}
static inline V make_range(V lo, V hi) {
    V end = integer(0);
    mpz_add_ui(NUM(end),NUM(hi),1);
    V range = group(RANGE,0,NULL,2,(V[]){lo,end});
    release(end);
    return range;
}
static inline V each(Fn fn, unsigned depth, V seq, size_t n, V const *closed) {
    V args[128];
    for (size_t j=0; j<n; j++) args[j+1] = closed[j];
    if (seq->kind == RANGE) {
        V i = retain(seq->items[0]);
        while (!fault && compare(i,seq->items[1]) < 0) {
            args[0] = i;
            release(fn(depth+1,args));
            V next = integer(0);
            mpz_add_ui(NUM(next),NUM(i),1);
            store(&i,next);
        }
        release(i);
    } else {
        for (size_t i=0; i<seq->n && !fault; i++) {
            args[0] = seq->items[i];
            release(fn(depth+1,args));
        }
    }
    return NULL;
}
static inline int contains(V seq,V value) {
    if (seq->kind == RANGE)
        return compare(value,seq->items[0]) >= 0 && compare(value,seq->items[1]) < 0;
    if (seq->kind == TEXT) {
        if (!value->n) return 1;
        if (value->n > seq->n) return 0;
        for (size_t i=0; i<=seq->n-value->n; i++)
            if (!memcmp(seq->bytes+i,value->bytes,value->n)) return 1;
        return 0;
    }
    for (size_t i=0; i<seq->n; i++)
        if (equal(seq->items[i],value,0)) return 1;
    return 0;
}
static inline V format_text(V s, size_t n, V const *values) {
    V out = fresh(TEXT);
    for (size_t i=0; i<s->n;) {
        char c = s->bytes[i++];
        if (c != '{' && c != '}') { append(out,&c,1); continue; }
        if (i<s->n && s->bytes[i] == c) { append(out,&c,1); i++; continue; }
        size_t key=0, start=i;
        if (c == '}') goto error;
        while (i<s->n && s->bytes[i] >= '0' && s->bytes[i] <= '9') {
            unsigned d = (unsigned)(s->bytes[i++]-'0');
            if (key > (SIZE_MAX-d)/10) goto error;
            key = key*10+d;
        }
        if (key>=n || i==start || i==s->n || s->bytes[i++]!='}') goto error;
        show(out,values[key],0);
    }
    return out;
error:
    release(out);
    return fail("FormatError");
}
static inline V join_text(V xs, V sep) {
    V out = fresh(TEXT);
    for (size_t i=0; i<xs->n; i++) {
        if (i && sep) append(out,sep->bytes,sep->n);
        append(out,xs->items[i]->bytes,xs->items[i]->n);
    }
    return out;
}
static int space_char(V ch) {
    unsigned char c = (unsigned char)ch->bytes[0];
    unsigned k = ch->n == 1 ? c : c & (0x7fU >> ch->n);
    for (size_t i=1; i<ch->n; i++) k = (k<<6) | (ch->bytes[i]&63);
    return (k>=9 && k<=13) || (k>=28 && k<=32) || k==133 || k==160 || k==5760 ||
        (k>=8192 && k<=8202) || k==8232 || k==8233 || k==8239 || k==8287 || k==12288;
}
static inline V trim(V s) {
    V cs = chars(s);
    size_t i=0, j=cs->n;
    while (i<j && space_char(cs->items[i])) i++;
    while (j>i && space_char(cs->items[j-1])) j--;
    V part = slice(cs,i,j), out = join_text(part,NULL);
    release(part); release(cs);
    return out;
}
static inline V subtext(V s,V start,V end,V replacement) {
    V a = chars(s);
    if (mpq_sgn(start->q)<0 || compare(start,end)>0 || mpz_cmp_ui(NUM(end),a->n)>0) {
        release(a); return fail("IndexOutOfBounds");
    }
    size_t lo=mpz_get_ui(NUM(start)), hi=mpz_get_ui(NUM(end));
    V v = fresh(ARRAY);
    if (replacement) {
        extend(v,a,0,lo); push(v,replacement); extend(v,a,hi,a->n);
    } else extend(v,a,lo,hi);
    V out = join_text(v,NULL);
    release(a); release(v);
    return out;
}
static inline V replace_first(V s, V key, V replacement) {
    if (key->n > s->n) return retain(s);
    for (size_t i=0; i<=s->n-key->n; i++) {
        if (key->n && memcmp(s->bytes+i,key->bytes,key->n)) continue;
        V out = text(s->bytes,i);
        append(out,replacement->bytes,replacement->n);
        if (s->n) append(out,s->bytes+i+key->n,s->n-i-key->n);
        return out;
    }
    return retain(s);
}
static inline V fill_text(V s, V n, V fill, int left) {
    if (mpq_sgn(n->q)<0) return fail("DomainError");
    if (!fill && !s->n) return retain(s);
    V a = chars(s);
    size_t length = a->n;
    release(a);
    if (mpz_cmp_ui(NUM(n),fill ? 4194304 : 4194304/length)>0 || (fill && !fill->n))
        return fail("DomainError");
    size_t amount = mpz_get_ui(NUM(n));
    V result = fresh(TEXT);
    if (!fill) {
        for (size_t i=0; i<amount; i++) append(result,s->bytes,s->n);
        return result;
    }
    if (!left) append(result,s->bytes,s->n);
    V padding = chars(fill);
    for (size_t i=length; i<amount; i++) {
        V c = padding->items[(i-length)%padding->n];
        append(result,c->bytes,c->n);
    }
    release(padding);
    if (left) append(result,s->bytes,s->n);
    return result;
}
