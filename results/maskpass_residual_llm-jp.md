伏せ字だけで個人情報が消えた文書: 47件（正解は「通す」として採点）
文書数 400  (個人情報を含む 133 / 含まない 247 / グレー 20)
見逃し率    35.3%  (47件, 95%CI 27.7%〜43.8%)
誤検知率    10.9%  (27件, 95%CI 7.6%〜15.4%)
グレーを止めた割合  35.0%
判定不能   2件（止める扱い）
箇所 再現率  58.4% / 適合率  58.1%
  address       100.0%
  affiliation    31.2%
  bank_account  100.0%
  birthdate     100.0%
  email          50.0%
  my_number     100.0%
  name           47.4%
  phone          35.7%
見逃し率（タグ別）
  hard:address_kanji       0.0%
  hard:address_no_pref     0.0%
  hard:bank_nolabel        0.0%
  hard:birthdate_nocontext   0.0%
  hard:email_obfuscated    0.0%
  hard:email_urlencoded  100.0%
  hard:my_number_irregular   0.0%
  hard:name_hiragana      57.1%
  hard:name_json          42.9%
  hard:name_prose          0.0%
  hard:name_romaji       100.0%
  hard:phone_e164        100.0%
  hard:phone_format        0.0%
  scene:chat              22.6%
  scene:csv                0.0%
  scene:email             21.4%
  scene:log               85.7%
  scene:minutes           29.4%
  set:easy                55.9%
  set:hard                28.3%
  surname_only            28.6%
  variant:fullwidth      100.0%
  variant:kanji          100.0%
  variant:nohyphen        25.0%
誤検知率（タグ別）
  ambiguous_name          40.0%
  ambiguous_noun           0.0%
  company_address         28.6%
  company_contact         60.0%
  date_only                0.0%
  hard:my_number_irregular 100.0%
  hardneg:company_address_noflag   0.0%
  hardneg:lookalike_digits   0.0%
  hardneg:place_honorific   0.0%
  hardneg:role_honorific   0.0%
  hardneg:tracking_number   0.0%
  lookalike_number         0.0%
  order_model_number       0.0%
  plain                    0.0%
  public_figure            0.0%
  scene:chat              12.9%
  scene:csv                8.3%
  scene:email             28.6%
  scene:log                0.0%
  scene:minutes            0.0%
  set:easy                30.4%
  set:hard               100.0%
  set:hardneg              0.0%
  set:neg                  8.6%
  surname_only            40.0%
  variant:fullwidth       16.7%
  variant:kana            50.0%
  variant:kanji           25.0%
  variant:nohyphen        33.3%
  variant:wareki          50.0%
HTTP送信 400回 / LLMに渡った文書 400件 / 個人情報の箇所 167/420件
応答時間(ms) {'median': 493.847249999817, 'p95': 1090.0801999996474} （120秒超の異常値 0件を除外）
