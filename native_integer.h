
/* The compiler supplies decimal blocks from its Unicode database. Explicit
 * casts accept decimal digits and separators. The library parser is ASCII. */
static int decimal_digit(unsigned cp, int cast) {
    if (cp >= '0' && cp <= '9') return (int)(cp - '0');
    if (!cast || cp < 128) return -1;
    static const unsigned zeros[] = {DECIMAL_ZEROS};
    size_t lo = 0, hi = sizeof zeros / sizeof *zeros;
    while (lo < hi) {
        size_t mid = lo + (hi-lo)/2;
        if (cp < zeros[mid]) hi = mid;
        else if (cp >= zeros[mid] + 10) lo = mid+1;
        else return (int)(cp - zeros[mid]);
    }
    return -1;
}

static inline V parse_integer(V s, int cast) {
    size_t i, end = trimmed_bounds(s, &i);
    int minus = i < end && s->bytes[i] == '-';
    if (i < end && (minus || s->bytes[i] == '+')) i++;
    /* Validate before handing a NUL-terminated decimal string to GMP. */
    if (end-i == SIZE_MAX) fatal("OutOfMemory");
    char *digits = memory(NULL, end-i+1, 1);
    size_t n = 0;
    int after_digit = 0;
    while (i < end) {
        unsigned cp = codepoint(s, &i);
        if (cast && cp == '_' && after_digit) {
            after_digit = 0;
            continue;
        }
        int d = decimal_digit(cp, cast);
        if (d < 0) goto invalid;
        digits[n++] = (char)('0' + d);
        after_digit = 1;
    }
    if (!after_digit) goto invalid;
    digits[n] = 0;
    V value = integer(0);
    if (mpz_set_str(NUM(value), digits, 10)) fatal("InvalidNumber");
    free(digits);
    if (minus) mpz_neg(NUM(value), NUM(value));
    return cast ? value : wrap(SOME, value);
invalid:
    free(digits);
    return cast ? fail("DomainError") : fresh(NONE);
}
