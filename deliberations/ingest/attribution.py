"""
帰属：資料の提出者区分と、発言者の区分（開発計画 §4.1・2026-10-03 改定＝その会議での役割）。

区分＝政務／事務局／府省・会議体／構成員（政府外）／外部（ヒアリング）／不明。推定しない＝記録・資料に
書かれた文字列（資料名・表紙・本文のページ表示・開催要領の出席者欄）からだけ決める。

資料の提出者の探し方：資料名 → 表紙の提出者の行 → 本文（作成者の表明・ページごとの「○○提出資料」）
→ どこにも無ければ会議資料の慣行により事務局（presenter_basis＝既定）。資料名が「…提出資料」なのに
型に当たらないものは既定にせず不明（誰かが出したと書いてある＝事務局ではない）。
"""
import re
import unicodedata
from dataclasses import dataclass, field

from deliberations.ingest.extract import page_lines, slide_pages
from deliberations.ingest.sources import Source

UNKNOWN = "不明"
SEIMU = "政務"
JIMU = "事務局"
FUSHO = "府省・会議体"
KOSEI = "構成員（政府外）"
GAIBU = "外部（ヒアリング）"

SEIMU_RE = re.compile(r"(内閣総理大臣|総理大臣|総理|大臣政務官|政務官|副大臣|大臣|内閣官房長官|官房長官)(\(代理\))?$|大臣|国家公安委員会委員長")
KOSEI_RE = re.compile(r"(構成員|委員|座長代理|座長|主査)$")
OFFICIAL_RE = re.compile(r"(統括官|審議官|参事官|事務局長|局長|次長|室長|部長|課長)$")
BODY_RE = re.compile(r"(省|庁|府|事務局|推進室|委員会|会議|研究会|本部|審議会)$")
EXTERNAL_RE = re.compile(r"株式会社|有限会社|代表取締役|取締役|社長|理事長|会長|協会|連合会|会議所|財団|社団|大学|機構|法人")
# ヒアリングの会議（Source.hearing）だけで外部と読む語（府省・委員・事務局の型に当たらない関係者）
HEARING_EXTERNAL_RE = re.compile(r"研究所|教授|弁護士|組合|連盟|(県|市|町|村)$")
# 大臣の科学技術顧問（CSTI の有識者議員懇談会の「沖外務大臣科技顧問」）＝SEIMU_RE の「大臣」に当てない
ADVISER_RE = re.compile(r"(科技|科学技術)顧問$")
# 宇宙政策委員会と部会・小委員会（Source.attendee_colon・observer_unknown の会議体）だけで使う型
STAFF_RE = re.compile(r"(参事官補佐|補佐|首席事務官|事務官|企画官|専門官|主査|研修員)$")
SPACE_AGENCY_RE = re.compile(r"^(JAXA|宇宙航空研究開発機構|CONSEO)")  # CONSEO＝衛星地球観測コンソーシアム（官民の協議体）
LOCAL_GOV_RE = re.compile(r"^(北海道|東京都|大阪府|京都府|[^\s省庁府]{2,3}県|[^\s省庁府県]{2,4}[市町村])(?!民|場)")
DATE_RE = re.compile(r"(\d{4}|令和\s*(\d+|元)|[○〇]+)\s*年\s*[\d○〇]+\s*月(\s*[\d○〇]+\s*日)?")


def _ns(s: str) -> str:
    return re.sub(r"\s", "", s or "")


def _is_secretariat(name: str, src: Source) -> bool:
    """その会議の事務局か：記録で確かめた事務局の名を含む、または会議名を含んで「事務局」で終わる。"""
    n = _ns(name)
    return any(_ns(x) in n for x in src.secretariat) or (_ns(src.name) in n and n.endswith("事務局"))


def _listed_as_secretariat(surname: str, head_text: str) -> bool:
    """出席者欄の事務局の節（「(事務局)」「〈事務局〉」「【事務局】」から次の括弧の見出しまで）に、その姓が書かれているか
    （Source.attendee_sections の会議体＝CSTI の有識者議員懇談会・ムーンショットの戦略推進会議）。"""
    if not surname:
        return False
    h = _ns(head_text)
    # 節の終わり＝次の括弧の見出し（「(文部科学省)」「(説明者)」「〈PD〉」）。名前の後ろの「(Web)」「(代理)」は節の見出しではない
    segs = re.findall(r"[(〈【]事務局[)〉】](.*?)(?=[(〈【](?!Web|WEB|web|オンライン|代理)[^)〉】]{1,12}[)〉】]|$)", h)
    return any(surname in seg for seg in segs)


def _in_secretariat_section(surname: str, head_text: str) -> bool:
    """出席者欄の「（事務局）」の節（次の「（…）」の節まで）に、その姓が書かれているか（規制改革推進会議の議事録の書式）。"""
    if not surname:
        return False
    h = _ns(head_text)
    return any(surname in seg for seg in re.findall(r"\(事務局\)(.*?)(?=\((?:委員等|関係者|有識者|説明者)\)|$)", h))


def _listed_after_colon(surname: str, head_text: str, src: Source) -> bool:
    """出席者欄の「所属：名前、名前」の型で、その会議の事務局の所属（src.secretariat）の「：」の後から、次の節の見出し
    （「(3)」「（３）」）か次の「所属：」までに、または「(4)事務局」の節に、その姓が書かれているか
    （Source.attendee_colon＝宇宙政策委員会と部会・小委員会）。"""
    if not surname or not src.secretariat:
        return False
    h = unicodedata.normalize("NFKC", _ns(head_text))
    # 部会・小委員会の型＝「(4)事務局 宇宙開発戦略推進事務局 風木局長、…」「(2)事務局(宇宙開発戦略推進事務局)…」の節（次の「(5)」まで）
    heads = "|".join(["事務局"] + [re.escape(unicodedata.normalize("NFKC", _ns(x))) for x in src.secretariat])
    if any(surname in seg for seg in re.findall(r"\(\d+\)(?:" + heads + r")(.*?)(?=\(\d+\)|$)", h)):
        return True  # 「(3)宇宙開発戦略推進事務局 風木事務局長、…」と節の見出しが事務局の名の回もある
    for name in src.secretariat:
        for seg in re.findall(re.escape(unicodedata.normalize("NFKC", _ns(name))) + r"[:](.*?)(?=\(\d+\)|[^、:()]{2,40}[:]|$)", h):
            if surname in seg:
                return True
    return False


def _observer_section(head_text: str) -> str:
    """出席者欄の「オブザーバー」の節（「(3)オブザーバー」から次の「(4)」の見出しまで）。無ければ空。"""
    h = unicodedata.normalize("NFKC", _ns(head_text))
    m = re.search(r"\(\d+\)オブザーバー?(.*?)(?=\(\d+\)|$)", h)  # 「(2)オブザーバ」と書く回もある
    return m.group(1) if m else ""


def _sections(head_text: str, title_re: str) -> list[str]:
    """出席者欄の「(N)<見出し>」の節（次の「(N)」まで）。"""
    h = unicodedata.normalize("NFKC", _ns(head_text))
    return re.findall(r"\(\d+\)(?:" + title_re + r")(.*?)(?=\(\d+\)|$)", h)


def _listed_under_agency(speaker: str, head_text: str, src: Source) -> bool:
    """「石井副理事長」＝出席者欄で「宇宙航空研究開発機構(JAXA):石井副理事長」と JAXA の所属の直後に書かれた名前か。"""
    if KOSEI_RE.search(speaker) or any(speaker.endswith(t) for t in src.member_titles) or len(speaker) < 3:
        return False
    h = unicodedata.normalize("NFKC", _ns(head_text))
    segs = re.findall(r"宇宙航空研究開発機構(?:\(JAXA\))?:([^:()]{0,40})", h)  # 「所属:名前」の型だけ（議題の一覧の機構名は見ない）
    return any(seg.startswith(speaker[:2]) for seg in segs)


def _is_observer(speaker: str, head_text: str, src: Source) -> bool:
    """発言者の頭の 2〜4 字（姓）が、出席者欄のオブザーバーの節に書かれているか（Source.observer_unknown）。
    委員・部会長などの構成員の肩書の発言者は見ない（オブザーバーと同じ姓の委員がいる＝「石井委員」と「石井理事」）。"""
    if KOSEI_RE.search(speaker) or any(speaker.endswith(t) for t in src.member_titles) or speaker.endswith("大臣"):
        return False  # 大臣は政務（第 117 回は出席者欄のオブザーバーの節に宇宙政策担当大臣が載る）
    seg = _observer_section(head_text)
    return bool(seg) and any(speaker[:k] in seg for k in (4, 3, 2) if len(speaker) > k)


# ── 発言者の区分 ───────────────────────────────────────────────────────────

def speaker_role(speaker: str, src: Source, head_text: str = "") -> str:
    """発言者（記録の見出しに書かれたとおり）→ 区分。head_text＝本文より前の出席者欄（開催要領）。"""
    s = _ns(speaker)
    if not s or s == UNKNOWN:
        return UNKNOWN
    if src.observer_unknown and _is_observer(s, head_text, src):
        return UNKNOWN  # 出席者欄のオブザーバー（JAXA の理事長・総理補佐官）＝区分は推定しない（運営者の決定 2026-12-04）
    if src.observer_unknown and (SPACE_AGENCY_RE.match(s) or _listed_under_agency(s, head_text, src)):
        return UNKNOWN  # 「JAXA森部長」「石井副理事長」＝国立研究開発法人（府省ではない）＝オブザーバーと同じく区分は推定しない
    if (src.attendee_colon and (OFFICIAL_RE.search(s) or STAFF_RE.search(s))
            and (sur := STAFF_RE.sub("", OFFICIAL_RE.sub("", s)))
            and any(sur in seg for seg in _sections(head_text, "有識者|講演者|説明者"))):
        return GAIBU  # 「鈴木事務局長」＝出席者欄の「(4)有識者 ASTEC 鈴木事務局長」（構成員でない出席者）＝官職の語で府省にしない
    if src.attendee_colon and STAFF_RE.search(s) and _listed_after_colon(STAFF_RE.sub("", s), head_text, src):
        return JIMU  # 「大段補佐」「宮下参事官補佐」「相川企画官」＝出席者欄の事務局の節に書かれた名前（「主査」も委員より先に見る）
    if src.attendee_colon and STAFF_RE.search(s) and re.match(r"^[^\s、]{1,8}?(省|庁)", s):
        return FUSHO  # 「文部科学省近藤企画官」＝府省の名が付いた職員
    if src.attendee_colon and LOCAL_GOV_RE.match(s) and not KOSEI_RE.search(s):
        return GAIBU  # 「和歌山県大原課長」＝射場の取組を説明した自治体（構成員でない出席者）＝官職の「課長」で府省にしない
    if s.endswith("氏") and (g := re.search(r"\(" + re.escape(s[:-1]) + r"([^()]{1,60})\)", _ns(head_text))):
        # 「○長澤仁志氏」＝出席者欄の「(長澤 仁志 一般社団法人日本船主協会会長)」の所属で読む
        org = g.group(1)
        if EXTERNAL_RE.search(org) or HEARING_EXTERNAL_RE.search(org) or re.search(r"[A-Za-z]", org):
            return GAIBU
        return FUSHO if re.search(r"(省|庁)", org) else UNKNOWN
    if src.hearing and (m := re.fullmatch(r"(.+?)\(([^()]{2,})\)", s)):
        return _hearing_paren_role(m.group(1), m.group(2), src, head_text)  # 括弧の中の官職の「大臣官房」で政務にしない
    if ADVISER_RE.search(s):
        return UNKNOWN  # 「沖外務大臣科技顧問」＝大臣の科学技術顧問（政務ではない・所属は記録に無い＝推定しない）
    if "大臣官房" in s and OFFICIAL_RE.search(s):
        pass  # 「奥野大臣官房審議官」＝官職（「大臣」で政務にしない）＝下の官職の判定へ
    elif "国家公安委員会委員長" in s or SEIMU_RE.search(s):
        return SEIMU
    if src.member_titles and any(s.endswith(t) and len(s) > len(t) for t in src.member_titles):
        return KOSEI  # 「○宮園議員」＝CSTI の有識者議員・「○染谷委員長」＝審議会の委員長（その会議体の構成員）
    if re.search(r"(会議|本部|審議会)議長(代理)?$", s):  # 「…会議議長」＝別の会議体の代表
        return FUSHO
    if re.search(r"議長(代理)?$", s):
        # 議長の肩書を出席者欄で読む：別の会議体の議長（「…会議議長」）は会議体の代表、総理なら政務
        sur = re.sub(r"議長(代理)?$", "", s)
        m = re.search(re.escape(sur) + r".{0,8}?([^\s]{0,30}?(会議|本部|審議会)議長(代理)?)", _ns(head_text)) if sur else None
        if m:
            return FUSHO
        return UNKNOWN
    if KOSEI_RE.search(s):
        return KOSEI
    if OFFICIAL_RE.search(s):  # 官職＝その会議の事務局の名が付いていれば事務局、それ以外は府省
        if _is_secretariat(s, src):
            return JIMU
        if src.hearing and _in_secretariat_section(OFFICIAL_RE.sub("", s), head_text):
            return JIMU  # 「大平参事官」＝出席者欄の（事務局）の節に書かれた名前
        if src.attendee_sections and _listed_as_secretariat(OFFICIAL_RE.sub("", s), head_text):
            return JIMU  # 「嶋崎参事官」＝出席者欄の事務局の節に書かれた名前
        if src.attendee_colon and _listed_after_colon(OFFICIAL_RE.sub("", s), head_text, src):
            return JIMU  # 「龍崎局長」＝出席者欄の「内閣府宇宙開発戦略推進事務局：龍崎事務局長、…」に書かれた名前
        # 「濱野事務局長」のように所属が無いときは、出席者欄で同じ姓の肩書を読む
        sur = OFFICIAL_RE.sub("", s)
        m = re.search(re.escape(sur) + r".{0,6}?([^\s]{0,40}?" + OFFICIAL_RE.pattern.rstrip("$") + ")", _ns(head_text)) if sur else None
        return JIMU if m and _is_secretariat(m.group(1), src) else FUSHO
    if s == "事務局" or _is_secretariat(s, src):
        return JIMU
    if EXTERNAL_RE.search(s):
        return GAIBU
    if BODY_RE.search(s):
        return FUSHO
    if src.hearing and HEARING_EXTERNAL_RE.search(s):
        return GAIBU  # 「菊永弁護士」＝ヒアリングの関係者
    return UNKNOWN


def _hearing_paren_role(org: str, person: str, src: Source, head_text: str) -> str:
    """ヒアリングの会議の「団体名（氏名 役職）」→ 区分。府省は府省・会議体（その会議の事務局の名・出席者欄の
    （事務局）の節の名前なら事務局）、それ以外の団体（企業・業界団体・自治体・研究機関）は外部（ヒアリング）。"""
    if SEIMU_RE.search(org):
        return SEIMU  # 「平大臣(ビデオメッセージ)」
    if _is_secretariat(org, src) or _in_secretariat_section(OFFICIAL_RE.sub("", person), head_text):
        return JIMU
    if EXTERNAL_RE.search(org) or HEARING_EXTERNAL_RE.search(org):
        return GAIBU
    if re.search(r"(省|庁|府)$", org):
        return FUSHO
    return GAIBU


# ── 資料の提出者 ───────────────────────────────────────────────────────────

@dataclass
class Presenter:
    presenter_type: str
    presenter: str
    basis: str            # 資料名／表紙／本文／既定／なし
    rule: str
    page_presenters: dict[str, str] = field(default_factory=dict)
    origin_body: str = ""
    origin_basis: str = ""
    evidence: str = ""


def clean_name(name: str) -> str:
    return re.sub(r"\s*[（(]PDF[^）)]*[）)]\s*$", "", name or "").strip()


def by_name(name: str, src: Source | None = None) -> Presenter | None:
    n = _ns(clean_name(name))
    hearing = bool(src and src.hearing)
    if hearing:  # 規制改革推進会議の書式：「…御提出資料」「当日投影資料 …提出資料」
        n = re.sub(r"御提出資料", "提出資料", re.sub(r"^当日(投影|配布)資料", "", n))
        n = re.sub(r"提出資料提出資料", "提出資料", n)
        n = re.sub(r"（分割版\d+）$", "", n)
    n = re.sub(r"(委員|構成員)(ご|御)提出資料$", r"\1提出資料", n)  # 「染谷委員ご提出資料」（経済産業省）
    rules = [
        (r"^(.+?)様提出資料", GAIBU, "「…様提出資料」＝敬称つき＝会議に招いた外部の提出者（日本成長戦略会議）"),
        (r"^(.+?有識者議員)提出資料", KOSEI, "「…有識者議員提出資料」＝合同開催の相手の会議の民間議員"),
        (r"^(.*?国家公安委員会委員長)提出資料", SEIMU, "「…国家公安委員会委員長提出資料」"),
        (r"^(.+?大臣)(提出)?資料", SEIMU, "「…大臣提出資料」"),
        (r"^(構成員)提出資料", KOSEI, "「構成員提出資料」（どの構成員かはページごと）"),
        (r"^(.+?(構成員|委員))(提出)?資料", KOSEI, "「…構成員・委員（提出）資料」"),
        (r"^(.+?座長(代理)?)(提出)?資料", KOSEI, "「…座長資料」"),
        (r"^(事務局)", JIMU, "「事務局…」"),
        (r"^(.+?(省|庁))提出資料", FUSHO, "「…省・庁提出資料」"),
        (r"^(.+?(会議|本部|審議会))提出資料" if hearing else r"^(.+?(会議|本部|研究会|審議会))提出資料", FUSHO,
         "「…会議提出資料」＝別の政府の会議体"),
        (r"^(.*?(株式会社|合同会社|法人|協会|連合会|会議所|大学|財団|機構|Corporation|Inc\.?|Ltd\.?|LLC).*?)提出資料", GAIBU,
         "「法人・団体名＋提出資料」"),
    ]
    for pat, typ, rule in rules:
        if m := re.match(pat, n):
            pres = m.group(1)
            return Presenter(typ, pres if pres != "構成員" else UNKNOWN, "資料名", rule)
    if hearing and (m := re.match(r"^(.+?)提出資料$", n)):
        return Presenter(GAIBU, m.group(1), "資料名", "ヒアリングの会議の「…提出資料」で、委員・事務局・府省の型に当たらない＝関係者（外部）")
    if re.match(r"^(.+?)提出資料$", n):
        return Presenter(UNKNOWN, re.sub(r"提出資料$", "", n), "資料名", "「…提出資料」だが区分の型に当たらない＝既定にしない")
    return None


def _classify_line(line: str, src: Source) -> tuple[str, str] | None:
    s = _ns(line)
    if not s or re.match(r"^(参考)?資料[\d\-－の・]*$", s):
        return None
    if ":" in s or re.match(r"^(議長|副議長|本部長|副本部長|構成員|座長|委員)", s):
        return None  # 名簿・組織図の役割の行（提出者の行ではない）
    if re.match(r"^[◎○〇●◆■□]", s):
        return None  # 組織図の箇条（「◎文科大臣」＝体制の図の担当大臣・提出者の行ではない）
    if s.endswith("殿"):
        return None  # 宛先（「文部科学大臣 阿部 俊子 殿」＝答申・申請書の宛先・提出者ではない）
    if "大臣" in s and len(s) <= 30 and not re.search(r"[、。()「」]", s) and not re.search(r"による|の判断|の決定|評価", s):
        return SEIMU, line.strip()  # 「文部科学大臣による認定の判断」「主務大臣評価の決定」＝文の一部は除く
    if "事務局" in s and len(s) <= 40:
        return (JIMU if _is_secretariat(s, src) else FUSHO), line.strip()
    if re.search(r"(省|庁)$", s) and len(s) <= 20:
        return FUSHO, line.strip()
    if re.search(r"(研究会|会議|本部|審議会)$", s) and len(s) <= 40:
        return FUSHO, line.strip()
    return None


def _is_meeting_line(line: str, src: Source) -> bool:
    s = _ns(line)
    names = [_ns(src.name)] + [_ns(a) for a in src.meeting_aliases]  # 表紙の会議の略称（「CSTI本会議」）も会議の名＝提出者ではない
    return any(re.fullmatch(r"(第\S{1,4}回)?" + re.escape(n) + r"(資料)?", s) for n in names)


def by_cover(path: str, src: Source) -> Presenter | None:
    """表紙（1 ページ目）の提出者の行：日付の行の後で、会議名だけの行を除いた最初の提出者の行。
    日付の無い 1 枚資料は、ページの中の「…大臣（氏名）」だけの行。"""
    lines = page_lines(path, 1)
    d = next((i for i, ln in enumerate(lines) if DATE_RE.fullmatch(_ns(ln)) or
              (DATE_RE.search(_ns(ln)) and len(_ns(ln)) <= 16)), None)
    cands = lines[d + 1: d + 5] if d is not None else [ln for ln in lines if "大臣" in ln and len(_ns(ln)) <= 30]
    # 表紙の中の組織名だけの短い行（【連絡先】の下の発表元など）も候補に足す（日付の後の行を優先）
    cands += [ln for ln in lines if ln not in cands and len(_ns(ln)) <= 30 and not re.search(r"[、。,()「」:]", ln)
              and re.search(r"(事務局|省|庁)$", _ns(ln))]
    for i, ln in enumerate(cands):
        if _is_meeting_line(ln, src):
            continue
        if c := _classify_line(ln, src):
            typ, pres = c
            nxt = cands[i + 1].strip() if i + 1 < len(cands) else ""
            after = lines[lines.index(ln) + 1] if ln in lines and lines.index(ln) + 1 < len(lines) else ""
            if typ == SEIMU and (_ns(nxt).endswith("殿") or _ns(after).endswith("殿")):
                continue  # 「文部科学大臣」の次の行（候補の並び・ページの上で）が「阿部 俊子 殿」＝2 行に分かれた宛先
            if typ == SEIMU and pres.endswith("大臣") and re.fullmatch(r"[^\s\d資料]{2,6}", _ns(nxt)):
                pres = f"{pres} {nxt}"  # 「…担当大臣」の次の行の氏名
            elif typ in (JIMU, FUSHO) and re.fullmatch(r"\S{1,15}(室|課|部|グループ)", _ns(nxt)):
                pres = f"{pres} {nxt}"  # 「…事務局」の次の行の室・課
            rule = "表紙の提出者の行（日付・会議名の行の後）" if d is not None else "1 枚資料の提出者の行"
            if typ == JIMU:
                rule += "。その会議の事務局（出席者欄の【事務局】と同じ組織）"
            return Presenter(typ, pres, "表紙", rule, evidence=" / ".join(cands[i:i + 2]) if pres != ln.strip() else ln.strip())
    return None


PD_RE = re.compile(r"プログラムディレクター|^(サブ)?PD(?=[^\s等の]{2,8}$)|\((サブ)?PD\)|\(SPD\)")
INSTITUTION_RE = re.compile(r"(大学|機構|法人|研究所|センター)(\([A-Za-z]{2,8}\))?$")


def by_cover_people(path: str, src: Source) -> Presenter | None:
    """表紙（1 ページ目の上の方）の、人・研究機関の提出者の行（Source.cover_people の会議体だけ）。
    ① 「プログラムディレクター(PD)國吉康夫」＝PD（研究者）＝提出者は書かれたとおり・区分は推定しない（不明）。名前が次の行なら足す。
    ② 氏名だけの行の次が「(…大学／研究所…」の所属の行＝人＝区分は推定しない（不明）。
    ③ 研究機関の名前だけの行（「JST研究開発戦略センター(CRDS)」）＝外部（発言者の EXTERNAL_RE と同じ扱い）。
    「【研究推進法人】…」のような括弧の見出しつきの行・一般の語（「研究推進法人」）は提出者の行にしない。"""
    import unicodedata
    lines = [ln.strip() for ln in page_lines(path, 1)[:16] if ln.strip()]
    for i, ln in enumerate(lines):
        s = _ns(unicodedata.normalize("NFKC", ln))
        nxt = _ns(unicodedata.normalize("NFKC", lines[i + 1])) if i + 1 < len(lines) else ""
        if len(s) > 40 or re.search(r"[、。「」]", s) or re.match(r"^[【●•・◆■□◎○〇※]", s):
            continue
        if PD_RE.search(s):
            # 名前が同じ行に無ければ、続く短い行（「福田」「敏男」のように姓と名が割れることがある）を 2 行まで足す
            parts = [ln.rstrip(":：")]
            if re.search(r"(ディレクター|\(S?PD\)|PD)[:：]?$", s):
                parts += [x for x in lines[i + 1:i + 3] if re.fullmatch(r"[^\s\d()（）:：]{1,5}", _ns(x))][:2]
            who = " ".join(parts)
            return Presenter(UNKNOWN, who, "表紙", "表紙のプログラムディレクターの行（PD は研究者＝区分は推定しない）", evidence=who)
        if ":" in s or "：" in s:
            continue
        if re.fullmatch(r"[^\s\d()]{2,6}", s) and nxt.startswith("(") and re.search(r"大学|機構|研究所|法人|センター", nxt):
            who = f"{ln} {lines[i + 1]}"
            return Presenter(UNKNOWN, who, "表紙", "表紙の氏名と所属の行（人＝区分は推定しない）", evidence=who)
        if INSTITUTION_RE.search(s) and not re.fullmatch(r"(研究推進|対象|当該)?(法人|機構|大学)", s) \
                and not re.search(r"会議|について|に向けた|プログラム", s):
            return Presenter(GAIBU, ln, "表紙", "表紙の研究機関の名前の行（発言者の EXTERNAL_RE と同じ扱い）", evidence=ln)
    return None


PAGE_LABEL = re.compile(r"^([^\s、。「」]{1,15}?(構成員|委員))提出資料$")  # ページの中の、その表示だけの行
AUTHORED = re.compile(r"(構成員|委員)が.{0,60}?(整理|作成|取りまとめ|とりまとめ)したもの")
ORIGIN = re.compile(r"「([^「」]{2,40}?(会議|本部|審議会|研究会))(\(以下[^)]*\))?」における議論を経て")


def by_body(path: str, src: Source) -> Presenter | None:
    pages = slide_pages(path)
    labels = {}
    for pg in pages:
        for ln in pg.text.splitlines():
            if m := PAGE_LABEL.match(_ns(ln)):
                labels[str(pg.no)] = m.group(1)
                break
    if labels:
        pp = {str(pg.no): labels.get(str(pg.no), UNKNOWN if pg.no > 1 else "（表紙）") for pg in pages}
        who = sorted(set(labels.values()))
        return Presenter(KOSEI, who[0] if len(who) == 1 else "ページごと（page_presenters）", "本文",
                         "各ページの「○○構成員・委員提出資料」の表示", page_presenters=pp if len(who) > 1 or len(labels) < len(pages) - 1 else {})
    for pg in pages[:3]:
        if AUTHORED.search(_ns(pg.text)):
            return Presenter(KOSEI, f"{src.name}の構成員（連名）", "本文", f"本文 p{pg.no} の作成者の表明（構成員が…整理したもの）")
    return None


def origin_of(path: str) -> tuple[str, str]:
    for pg in slide_pages(path):
        if m := ORIGIN.search(_ns(pg.text)):
            return m.group(1), f"本文 p{pg.no}「…{m.group(0)[:40]}…」"
    return "", ""


def _strict_org(org: str, src: Source) -> str | None:
    """Source.presenter_strict の資料名に書かれた提出者 → 区分（None＝資料名では決めない）。"""
    o = _ns(unicodedata.normalize("NFKC", org))
    if o in ("事務局", "宇宙事務局") or _is_secretariat(o, src):
        return JIMU
    if SPACE_AGENCY_RE.match(o) or "宇宙航空研究開発機構" in o:
        return UNKNOWN  # JAXA・CONSEO＝発言者と同じく区分は推定しない
    if re.search(r"(省|庁|内閣府)$", o) or o in ("内閣衛星情報センター", "内閣官房"):
        return FUSHO
    if EXTERNAL_RE.search(o) or re.search(r"\(株\)|(県|市|町|村)$|^北海道", o):
        return GAIBU
    return UNKNOWN


def _strict_by_name(name: str, src: Source) -> Presenter | None:
    """宇宙政策委員会と部会・小委員会の資料名の型（「三菱重工業株式会社の説明資料」「基盤技術の開発戦略（ASTEC）」
    「…について【経済産業省】」「鹿児島県における射場に関する取組と課題」「…和歌山県発表資料」）。"""
    n = re.sub(r"\s", "", unicodedata.normalize("NFKC", clean_name(name)))
    n = re.sub(r"[①-⑳]$|\d$", "", n)
    n = re.sub(r"^第\d+回\S*?(委員会|部会)(?=\S)", "", n)  # 「第7回宇宙輸送小委員会和歌山県発表資料」
    pats = [r"^(.+?)の?説明資料$",
            r"(?:\(|【)([^()【】]*(?:\([^()]*\)[^()【】]*)?)(?:\)|】)$",           # 末尾の（団体名）【府省名】
            r"^(.+?\([A-Za-z][A-Za-z\-]{2,11}\))(?:の紹介|による|「)",            # 「…コンソーシアム(CONSEO)による」
            r"^((?:北海道|福島・)?[^\s・]{0,5}(?:県|市|町|村)|北海道)(?:における|の取組)",
            r"(\S{2,4}(?:県|市|町|村))発表資料$",
            r"((?:外務|総務|防衛|文部科学|経済産業|国土交通|農林水産|環境|厚生労働|法務|財務)省|[^\sにたる]{1,4}庁)の取組",  # 「…に係る防衛省の取組」
            r"^(JAXA)における"]                                                     # 「JAXA における宇宙安全保障に関する取組」
    for k, pat in enumerate(pats):
        if not (m := re.search(pat, n)):
            continue
        org = "担当省庁" if m.group(1).endswith("担当省庁") else m.group(1)  # 「…進捗報告 担当省庁説明資料」
        if k == 1 and not (re.search(r"(省|庁)$|\(株\)|株式会社|^[A-Za-z][A-Za-z\-]{2,11}$", org) or EXTERNAL_RE.search(org)):
            continue  # 「（案）」「（概要）」「（COPUOS）参加結果」などは提出者ではない
        typ = _strict_org(org, src)
        if typ:
            return Presenter(typ, org, "資料名", "資料名の提出者（「…の説明資料」「…（団体名）」「…県における…」）＝第 5 便の会議体")
    return None


def _strict_cover_org(path: str, src: Source) -> Presenter | None:
    """表紙（1 ページ目の上の 16 行）の組織・人の行（第 5 便の会議体だけ）：「国立研究開発法人宇宙航空研究開発機構」「CONSEO」
    ＝不明（区分は推定しない）・「ESRIジャパン株式会社」「委託事業者:GITAI Japan株式会社」「防衛研究所 福島康仁」「千葉工業大学」
    「和歌山県商工労働部…」＝外部・「文部科学省研究開発局」「気象庁情報基盤部…」「内閣官房国家情報局」＝府省。
    題名の行（「…について」「…による…」）・図の箇条（「•」）・「契約相手方:…」・写真の説明は読まない。名簿の見出し
    （「構成委員」「検討事項」）から後は読まない（構成員の所属を提出者と読まない）。"""
    for ln in [x.strip() for x in page_lines(path, 1)[:16] if x.strip()]:
        s = _ns(unicodedata.normalize("NFKC", ln))
        if re.match(r"^(構成委員|構成員|委員名簿|検討事項|出席者)", s):
            break
        if s == "国立研究開発法人":
            continue  # 「国立研究開発法人」「宇宙航空研究開発機構」と 2 行に割れる表紙＝次の行で読む
        if len(s) > 40 or re.search(r"[、。「」]", s) or _is_meeting_line(ln, src) or DATE_RE.search(s) and len(s) <= 16:
            continue
        if m := re.match(r"委託事業者[:：](.+)$", s):
            return Presenter(GAIBU, m.group(1), "表紙", "表紙の「委託事業者:…」（第 5 便）")
        if re.match(r"^[•・◆■□●○◎※▶➢]", s) or ":" in s or re.search(r"(について|による|に向けて|の方向性|における|成果報告|府省等|関係省庁|大臣会合)", s):
            continue  # 題名の行・図の箇条・「契約相手方:…」
        if re.search(r"宇宙航空研究開発機構|^JAXA$|CONSEO", s):
            return Presenter(UNKNOWN, ln, "表紙", "表紙の JAXA・CONSEO の行＝区分は推定しない（第 5 便）")
        if EXTERNAL_RE.search(s) or re.search(r"研究所|教授|研究員|CEO|代表|^\S{2,3}県\S*(部|課|局)", s):
            return Presenter(GAIBU, ln, "表紙", "表紙の企業・大学・研究所・自治体の行（第 5 便）")
        if not s.startswith("(") and re.match(r"^(内閣官房|[^\s]{1,6}(省|庁))\S{0,20}(局|部|課|室|センター)?$", s):
            return Presenter(FUSHO, ln, "表紙", "表紙の府省の行（第 5 便）")
    return None


_STRICT_COVER_OK = re.compile(r"^((内閣府)?宇宙開発戦略推進事務局.*|内閣府.*|推進事務局|宇宙開発戦略本部|内閣衛星情報センター|"
                              r"[^\sをがのに]{2,10}(省|庁)(\S{0,15}(局|部|課|室))?|[^\sをがのに前]{0,12}大臣)$")


def material_presenter(row: dict, src: Source) -> Presenter:
    """目録の 1 行（資料・参考資料）→ 提出者。"""
    if src.presenter_strict and (sp := _strict_by_name(row.get("material_name", ""), src)):
        sp.origin_body, sp.origin_basis = origin_of(row["path"])
        return sp
    name = _ns(clean_name(row.get("material_name", "")))
    p = by_name(row.get("material_name", ""), src)
    if not p and (re.search(r"名簿", name) or re.search(r"(会議|本部|チーム)構成員$", name)):
        res = Presenter(JIMU, JIMU, "既定", "名簿＝会議資料の慣行により事務局（M0 の確認）")
    elif p and p.presenter_type != KOSEI or (p and p.presenter != UNKNOWN):
        res = p
    elif p and p.presenter_type == KOSEI:  # 「構成員提出資料」＝区分は資料名・提出者はページごと
        b = by_body(row["path"], src)
        res = Presenter(KOSEI, b.presenter if b else UNKNOWN, "資料名" if not b else "本文",
                        p.rule + ("／" + b.rule if b else ""), page_presenters=b.page_presenters if b else {})
    elif src.presenter_strict and (c := by_cover(row["path"], src)):
        pres = _ns(unicodedata.normalize("NFKC", c.presenter))
        pres = re.sub(r"^[\d.]+", "", DATE_RE.sub("", pres, count=1) if DATE_RE.match(pres) else pres)
        if len(pres) == 1:  # 表紙の「防」「衛」「省」が 1 字ずつの行＝続く 1 字の行を合わせる
            ls = [_ns(x) for x in page_lines(row["path"], 1)]
            k = max(i for i, x in enumerate(ls) if x == pres)
            j = k
            while j > 0 and len(ls[j - 1]) == 1:
                j -= 1
            pres = "".join(ls[j:k + 1])
            c = Presenter(c.presenter_type, pres, c.basis, c.rule + "（1 字ずつの行を合わせた）", evidence=c.evidence)
        if SPACE_AGENCY_RE.search(pres) or "宇宙航空研究開発機構" in pres:
            res = Presenter(UNKNOWN, c.presenter, "表紙", "表紙の提出者の行が JAXA・CONSEO＝区分は推定しない（第 5 便）")
        elif _STRICT_COVER_OK.match(pres):
            res = c
        elif co := _strict_cover_org(row["path"], src):
            res = co
        else:
            # 名前も不明＝型に当たらない行（写真の説明「締めくくり発言をする城内大臣」・題の一部）を提出者の名前として返さない
            res = Presenter(UNKNOWN, UNKNOWN, "表紙", "表紙の行が府省・事務局・大臣の型に当たらない（写真の説明・企業の部門名など）＝既定にしない（第 5 便）",
                            evidence=c.evidence or c.presenter)
    elif src.presenter_strict and (co := _strict_cover_org(row["path"], src)):
        res = co
    else:
        res = by_cover(row["path"], src) or (by_cover_people(row["path"], src) if src.cover_people else None) or \
            by_body(row["path"], src) or \
            Presenter(JIMU, JIMU, "既定", "提出者の記載なし（資料名・表紙・本文）＝会議資料の慣行により事務局")
    res.origin_body, res.origin_basis = origin_of(row["path"])
    return res
