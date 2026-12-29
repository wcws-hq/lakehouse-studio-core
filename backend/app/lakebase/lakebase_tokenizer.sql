-- Copyright (c) 2026 Sohaib Khan. All rights reserved.
-- SPDX-License-Identifier: Apache-2.0
--
-- lakebase_tokenizer @VERSION@: Chinese, Japanese and Korean full-text search on stock PostgreSQL.
--
-- Loaded by app/lakebase/search.py into one database, by the administrator role, inside one transaction. Safe to run again: every statement is
-- CREATE OR REPLACE or IF NOT EXISTS. The functions are IMMUTABLE and PARALLEL SAFE, so they work in generated columns and expression indexes.
--
-- What it does: the text is normalised (Unicode NFKC, so full-width letters and digits and half-width kana become their ordinary forms, then lower
-- case) and cut into runs by script. A run of Han, kana or hangul characters becomes every single character plus every pair of neighbouring characters
-- (overlapping bigrams), each at the position of its first character. Any other run (Latin, digits, Cyrillic and so on) becomes one lower-cased word.
-- A query is cut the same way. A run of two or more characters becomes the phrase of its bigrams (every pair must follow the one before it), which
-- matches exactly the documents containing that run as a substring. A single character matches through the single-character entries.
--
-- What it is not: a dictionary tokenizer. There is no word list, no morphology and no stemming, and Traditional and Simplified forms stay different.

create schema if not exists lakebase_tokenizer;
comment on schema lakebase_tokenizer is 'lakebase_tokenizer @VERSION@: CJK full-text search by overlapping bigrams. Managed by Lakehouse Studio; do not edit.';

create or replace function lakebase_tokenizer.version() returns text
language sql immutable parallel safe as $f$ select '@VERSION@'::text $f$;

-- The characters of each script as the inside of a bracket expression (explicit ranges, so the result does not depend on the database's locale).
create or replace function lakebase_tokenizer.script_class(kind text) returns text
language sql immutable parallel safe strict as $f$
  select case kind
    -- Han: extensions A, unified ideographs, compatibility ideographs, extensions B to F and the compatibility supplement, the iteration marks, radicals
    when 'han' then '\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U0002fa1f\u3005-\u3007\u303b\u2e80-\u2fdf'
    -- kana: hiragana, katakana (with the long vowel mark and the small extensions)
    when 'kana' then '\u3041-\u3096\u309d-\u309f\u30a1-\u30fa\u30fc-\u30ff\u31f0-\u31ff'
    -- hangul: conjoining jamo, compatibility jamo, extended jamo, syllables
    when 'hangul' then '\u1100-\u11ff\u3131-\u318e\ua960-\ua97f\uac00-\ud7a3\ud7b0-\ud7ff'
    -- separators: white space, ASCII punctuation (the underscore stays in words), Latin-1 and general punctuation, CJK punctuation, the katakana middle dot
    when 'sep' then ' \t\n\r\f\v!-/:-@\[-\^`{-~\u00a0-\u00bf\u00d7\u00f7\u2000-\u206f\u3000-\u3004\u3008-\u3020\u3030\u303d-\u303f\u30fb\ufe10-\ufe1f\ufe30-\ufe6f\ufffd'
  end
$f$;

-- The pattern that cuts a normalised text into runs; one capture group per run. This is where the three configurations differ:
--   tokenizer_chinese   Han, kana and hangul are three kinds of run
--   tokenizer_japanese  Han and kana form one run (a word such as 食べ物 or お問い合わせ mixes them); hangul is its own run
--   tokenizer_korean    Han (hanja) and hangul form one run (大韓민국); kana is its own run
create or replace function lakebase_tokenizer.run_pattern(config text) returns text
language plpgsql immutable parallel safe strict as $f$
declare
  han text := lakebase_tokenizer.script_class('han');
  kana text := lakebase_tokenizer.script_class('kana');
  hangul text := lakebase_tokenizer.script_class('hangul');
  sep text := lakebase_tokenizer.script_class('sep');
begin
  return case config
    when 'tokenizer_chinese' then format('([%1$s]+|[%2$s]+|[%3$s]+|[^%4$s%1$s%2$s%3$s]+)', han, kana, hangul, sep)
    when 'tokenizer_japanese' then format('([%1$s%2$s]+|[%3$s]+|[^%4$s%1$s%2$s%3$s]+)', han, kana, hangul, sep)
    when 'tokenizer_korean' then format('([%1$s%3$s]+|[%2$s]+|[^%4$s%1$s%2$s%3$s]+)', han, kana, hangul, sep)
    else null
  end;
end
$f$;

create or replace function lakebase_tokenizer.check_config(config text) returns text
language plpgsql immutable parallel safe strict as $f$
begin
  if config not in ('tokenizer_chinese', 'tokenizer_japanese', 'tokenizer_korean') then
    raise exception 'unknown tokenizer configuration "%": use tokenizer_chinese, tokenizer_japanese or tokenizer_korean', config using errcode = '22023';
  end if;
  return config;
end
$f$;

-- The runs of a text: its order, the run, whether it is made of Han, kana or hangul characters, its length in characters, and the position of its first
-- character. A word takes one position and every run is followed by one empty position, so a phrase never reaches across two runs.
create or replace function lakebase_tokenizer.runs(config text, doc text)
returns table (ord int, run text, cjk boolean, len int, base int)
language sql immutable parallel safe strict as $f$
  with m as (
    select r.ord::int as ord, (r.m)[1] as run
    from regexp_matches(lower(normalize(doc, nfkc)), lakebase_tokenizer.run_pattern(lakebase_tokenizer.check_config(config)), 'g') with ordinality as r(m, ord)
  ), k as (
    select ord, run, left(run, 1) ~ ('[' || lakebase_tokenizer.script_class('han') || lakebase_tokenizer.script_class('kana') || lakebase_tokenizer.script_class('hangul') || ']') as cjk,
           char_length(run) as len
    from m
  )
  select ord, run, cjk, len,
         (1 + coalesce(sum(case when cjk then len else 1 end + 1) over (order by ord rows between unbounded preceding and 1 preceding), 0))::int as base
  from k
$f$;

-- Every entry of a text with its position: the whole word of a word run; the characters and the character pairs of a CJK run.
create or replace function lakebase_tokenizer.tokens(config text, doc text)
returns table (lexeme text, pos int)
language sql immutable parallel safe strict as $f$
  with r as materialized (select * from lakebase_tokenizer.runs(config, doc))
  select left(r.run, 255), r.base from r where not r.cjk
  union all
  select x.lexeme, r.base + c.i - 1
  from r
  cross join lateral (
    select u.ch, u.i, lead(u.ch) over (order by u.i) as nxt
    from unnest(string_to_array(r.run, null)) with ordinality as u(ch, i)
  ) c
  cross join lateral (select c.ch as lexeme union all select c.ch || c.nxt where c.nxt is not null) x
  where r.cjk
$f$;

-- The distinct entries of a text in order of appearance (a debugging aid and a preview).
create or replace function lakebase_tokenizer.tokenize(config text, doc text) returns text[]
language sql immutable parallel safe strict as $f$
  select coalesce(array_agg(lexeme order by first_pos, char_length(lexeme), lexeme), '{}')
  from (select lexeme, min(pos) as first_pos from lakebase_tokenizer.tokens(config, doc) group by lexeme) t
$f$;

-- A lexeme as a quoted literal of tsvector and tsquery source.
create or replace function lakebase_tokenizer.lexeme_literal(lexeme text) returns text
language sql immutable parallel safe strict as $f$ select '''' || replace(replace(lexeme, '\', '\\'), '''', '''''') || '''' $f$;

-- A tsvector for a GIN index. A tsvector keeps positions up to 16383, so a longer value wraps around: its phrases still match, and a phrase that
-- straddles a wrap point is missed.
create or replace function lakebase_tokenizer.to_tsvector_cjk(config text, doc text) returns tsvector
language sql immutable parallel safe strict as $f$
  select coalesce(string_agg(lakebase_tokenizer.lexeme_literal(g.lexeme) || ':' || g.positions, ' '), '')::tsvector
  from (
    select lexeme, string_agg(distinct (((pos - 1) % 16000) + 1)::text, ',') as positions
    from lakebase_tokenizer.tokens(config, doc)
    group by lexeme
  ) g
$f$;

-- The query of a text as tsquery source: every run is a term (one entry, or the phrase of the bigrams of a CJK run), all joined with &. Null when the text
-- holds no run.
create or replace function lakebase_tokenizer.query_text(config text, q text) returns text
language sql immutable parallel safe strict as $f$
  select string_agg(
    case when not r.cjk or r.len = 1
      then lakebase_tokenizer.lexeme_literal(left(r.run, 255))
      else '(' || (select string_agg(lakebase_tokenizer.lexeme_literal(w.ch || w.nxt), ' <-> ' order by w.i)
                   from (select u.ch, u.i, lead(u.ch) over (order by u.i) as nxt from unnest(string_to_array(r.run, null)) with ordinality as u(ch, i)) w
                   where w.nxt is not null) || ')'
    end, ' & ' order by r.ord)
  from lakebase_tokenizer.runs(config, q) r
$f$;

-- Every word of the text must match (like plainto_tsquery); a CJK run must match as a whole.
create or replace function lakebase_tokenizer.plainto_tsquery_cjk(config text, q text) returns tsquery
language sql immutable parallel safe strict as $f$
  select coalesce(lakebase_tokenizer.query_text(config, q), '')::tsquery
$f$;

-- The text may use the operators & | ! and parentheses around its terms (like to_tsquery); two terms with nothing between them mean &.
create or replace function lakebase_tokenizer.to_tsquery_cjk(config text, q text) returns tsquery
language plpgsql immutable parallel safe strict as $f$
declare
  piece text;
  part text;
  built text := '';
  prev text := 'start';
begin
  perform lakebase_tokenizer.check_config(config);
  for piece in select (m)[1] from regexp_matches(q, '([&|!()]|[^&|!()]+)', 'g') as m loop
    if piece in ('&', '|') then
      built := built || ' ' || piece || ' ';
      prev := 'binary';
    elsif piece = '!' then
      if prev in ('term', 'close') then built := built || ' & '; end if;
      built := built || '!';
      prev := 'not';
    elsif piece = '(' then
      if prev in ('term', 'close') then built := built || ' & '; end if;
      built := built || '(';
      prev := 'open';
    elsif piece = ')' then
      built := built || ')';
      prev := 'close';
    else
      part := lakebase_tokenizer.query_text(config, piece);
      if part is not null then
        if prev in ('term', 'close') then built := built || ' & '; end if;
        built := built || '(' || part || ')';
        prev := 'term';
      end if;
    end if;
  end loop;
  begin
    return built::tsquery;
  exception when syntax_error then
    raise exception 'cannot read this text as a search with operators: put a word on each side of & and |, a word after !, and close every parenthesis' using errcode = '42601';
  end;
end
$f$;

grant usage on schema lakebase_tokenizer to public;
revoke create on schema lakebase_tokenizer from public;
