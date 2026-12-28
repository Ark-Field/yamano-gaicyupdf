import os
import io
import re
import requests
import pandas as pd
import streamlit as st
from datetime import date, datetime
from reportlab.lib.pagesizes import landscape, A5
from reportlab.lib import colors
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont

# ==========================================
# ページ基本設定
# ==========================================
st.set_page_config(page_title="発注管理・発注書＆期間集計ツール", layout="wide")
st.title("📦 発注書作成 & 期間集計ツール")

# ==========================================
# 🔐 認証チェック（URLパラメータからのアクセスの場合は自動バイパス）
# ==========================================
query_params = st.query_params
url_order_no = query_params.get("ord", "")

if "authenticated" not in st.session_state:
    st.session_state.authenticated = False

# @pocketのボタン等からURLパラメータ（ord）付きで飛んできた場合は認証を自動通過
if url_order_no:
    st.session_state.authenticated = True

if not st.session_state.authenticated:
    st.subheader("🔒 ログイン認証が必要です")
    
    # Secretsからパスワードを取得（未設定の場合はデフォルト "admin1234"）
    correct_password = st.secrets.get("APP_PASSWORD", "admin1234")
    
    entered_password = st.text_input("パスワードを入力してください", type="password")
    
    if st.button("ログイン", type="primary"):
        if entered_password == correct_password:
            st.session_state.authenticated = True
            st.success("✨ ログインに成功しました！")
            st.rerun()
        else:
            st.error("❌ パスワードが間違っています。")
            
    st.stop()

# ==========================================
# @pocket認証設定 (Streamlit Secretsから読み込み)
# ==========================================
try:
    POCKET_API_KEY = st.secrets["POCKET_API_KEY"]
    st.sidebar.success("🔑 APIキー設定完了 (Secretsから読込)")
except Exception:
    POCKET_API_KEY = ""
    st.sidebar.error("⚠️ Secretsに `POCKET_API_KEY` が設定されていません。")

POCKET_BASE_URL = "https://app050.at-pocket.com/seihon01_bb"
APP_ID = 41  # 発注アプリのApp ID

# サイドバーにログアウトボタンを設置
if st.sidebar.button("🚪 ログアウト"):
    st.session_state.authenticated = False
    st.rerun()

# ==========================================
# 項目名（日本語ラベル）のマッピング辞書
# ==========================================
LABEL_MAPPINGS = {
    "field-151": { # 用紙発注
        "field-151_1": "用途", "field-151_22": "納品先", "field-151_2": "用紙銘柄",
        "field-151_25": "原紙サイズ", "field-151_4": "斤量", "field-151_3": "目",
        "field-151_20": "全判紙数", "field-151_26": "断裁後サイズ", "field-151_35": "納入枚数",
        "field-151_17": "納入日", "field-151_23": "時間", "field-151_24": "備考",
        "field-151_18": "発注先", "field-151_16": "発注者", "field-151_39": "発注済",
    },
    "field-162": { # 印刷発注
        "field-162_19": "用途", "field-162_17": "納品先", "field-162_1": "用紙銘柄",
        "field-162_2": "印刷サイズ", "field-162_21": "斤量", "field-162_20": "目",
        "field-162_25": "用紙入数",
        "field-162_6": "通数", "field-162_7": "頁数", "field-162_9": "色表",
        "field-162_10": "色裏", "field-162_11": "台数", "field-162_12": "版数",
        "field-162_13": "納入日", "field-162_18": "時間", "field-162_24": "仕上サイズ",
        "field-162_22": "個数", "field-162_16": "備考",
        "field-162_5": "発注先", "field-162_14": "発注者", "field-162_26": "発注済",
    },
    "field-153": { # 製本発注
        "field-153_1": "用途", "field-153_31": "納品先", "field-153_33": "製本",
        "field-153_34": "加工", "field-153_29": "詳細", "field-153_8": "部数",
        "field-153_26": "納入日", "field-153_32": "時間", "field-153_12": "備考",
        "field-153_27": "発注先", "field-153_9": "発注者", "field-153_35": "発注済",
    },
    "field-155": { # その他発注
        "field-155_6": "発注先", "field-155_10": "納品先", "field-155_7": "数量",
        "field-155_3": "仕入単価", "field-155_9": "合計金額", "field-155_4": "納入日",
        "field-155_8": "時間", "field-155_1": "作業内容・仕様", "field-155_11": "備考",
        "field-155_5": "発注者", "field-155_12": "発注済",
    }
}

def _is_ordered_done(val) -> bool:
    if isinstance(val, list):
        return any(str(v).strip() == "済" for v in val)
    return str(val or "").strip() == "済"

def _sanitize_filename(name: str) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|]', "_", str(name or "")).strip()
    return cleaned or "未設定"

def parse_sub_table(sub_list, target_field_id):
    flattened = []
    mapping = LABEL_MAPPINGS.get(target_field_id, {})
    if isinstance(sub_list, list):
        for item in sub_list:
            if isinstance(item, dict):
                sub_id = item.get("recordSubId", "")
                rec_inner = item.get("record", {})
                row_data = {"明細ID": sub_id}
                if isinstance(rec_inner, dict):
                    for k, v in rec_inner.items():
                        jp_label = mapping.get(k, k)
                        row_data[jp_label] = v
                flattened.append(row_data)
    return flattened

def fetch_records_with_date_query(start_d, end_d, limit_count=500):
    url = f"{POCKET_BASE_URL}/api/apps/{APP_ID}/records"
    headers = {"X-At-Pocket-API-Key": POCKET_API_KEY, "Accept": "application/json"}
    
    query_parts = []
    if start_d:
        query_parts.append(f'updatedAt >= "{start_d} 00:00:00"')
    if end_d:
        query_parts.append(f'updatedAt <= "{end_d} 23:59:59"')
        
    params = {
        "sort": "-recordId",
        "limit": limit_count
    }
    if query_parts:
        params["query"] = " and ".join(query_parts)

    try:
        response = requests.get(url, headers=headers, params=params, timeout=35)
        if response.status_code == 200:
            result = response.json()
            return result.get("records", result.get("Data", result.get("Records", [])))
        else:
            params_fallback = {"sort": "-recordId", "limit": 200}
            response_fb = requests.get(url, headers=headers, params=params_fallback, timeout=35)
            if response_fb.status_code == 200:
                res_data = response_fb.json()
                return res_data.get("records", res_data.get("Data", res_data.get("Records", [])))
    except Exception as e:
        st.error(f"API通信エラー（タイムアウト等）: {e}")
    return []

def fetch_record_by_order(order_no):
    url = f"{POCKET_BASE_URL}/api/apps/{APP_ID}/records"
    headers = {"X-At-Pocket-API-Key": POCKET_API_KEY, "Accept": "application/json"}
    params = {"query": f'field-95 = "{order_no}"'}
    try:
        response = requests.get(url, headers=headers, params=params, timeout=15)
        if response.status_code == 200:
            result = response.json()
            records = result.get("records", result.get("Data", result.get("Records", [])))
            for item in records:
                rec_body = item.get("record", item)
                merged = {**item, **rec_body}
                if str(merged.get("field-95", "")) == str(order_no):
                    return merged
    except Exception as e:
        st.error(f"API通信エラー: {e}")
    return None

def generate_excel_download(lists_by_type, start_str, end_str):
    output = io.BytesIO()
    with pd.ExcelWriter(output, engine='openpyxl') as writer:
        for type_name, rows in lists_by_type.items():
            if rows:
                df = pd.DataFrame(rows)
                df.to_excel(writer, sheet_name=type_name, index=False)
            else:
                df = pd.DataFrame(columns=["メッセージ"])
                df.loc[0] = ["該当データなし"]
                df.to_excel(writer, sheet_name=type_name, index=False)
    output.seek(0)
    return output.getvalue()

# ==========================================
# PDF生成関数 (A5横サイズ・FAX向け白背景仕様)
# ==========================================
def _calc_col_widths(char_counts, total_width=555.0):
    total_chars = sum(char_counts)
    if total_chars <= 0:
        return [total_width / len(char_counts)] * len(char_counts)
    return [total_width * (c / total_chars) for c in char_counts]

def _is_numeric_value(val):
    if val is None:
        return False
    s = str(val).strip()
    if not s:
        return False
    zen_to_han = str.maketrans("０１２３４５６７８９，．－＋", "0123456789,.-+")
    cleaned = s.translate(zen_to_han).replace(",", "").replace("円", "").strip()
    return bool(re.fullmatch(r"[+-]?\d+(?:\.\d+)?", cleaned))

def _fmt_bold_cell(text):
    s = str(text if text is not None else "")
    return f"<b>{s}</b>" if s != "" else ""

def generate_order_pdf(rec, sub_type, supplier_name, rows_data):
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=landscape(A5), leftMargin=20, rightMargin=20, topMargin=20, bottomMargin=20)
    
    font_path = "NotoSansJP-Regular.ttf"
    if os.path.exists(font_path):
        pdfmetrics.registerFont(TTFont('NotoSansJP', font_path))
        font_name = 'NotoSansJP'
    else:
        font_name = 'Helvetica'
        
    BORDER_DARK = colors.HexColor('#222222')
    BORDER_LIGHT = colors.HexColor('#888888')
    TEXT_DARK = colors.HexColor('#111111')
    
    title_style = ParagraphStyle('TitleStyle', fontName=font_name, fontSize=12, leading=14, textColor=TEXT_DARK, alignment=1)
    cell_left_style = ParagraphStyle('CellLeftStyle', fontName=font_name, fontSize=7, leading=9, textColor=TEXT_DARK, alignment=0)
    cell_center_style = ParagraphStyle('CellCenterStyle', fontName=font_name, fontSize=7, leading=9, textColor=TEXT_DARK, alignment=1)
    cell_right_style = ParagraphStyle('CellRightStyle', fontName=font_name, fontSize=7, leading=9, textColor=TEXT_DARK, alignment=2)
    header_cell_style = ParagraphStyle('HeaderCellStyle', fontName=font_name, fontSize=7, leading=8.5, textColor=TEXT_DARK, alignment=1)
    issuer_style = ParagraphStyle('IssuerStyle', fontName=font_name, fontSize=7.5, leading=10, textColor=TEXT_DARK)
    date_style = ParagraphStyle('DateStyle', fontName=font_name, fontSize=8, leading=10, textColor=TEXT_DARK, alignment=2)
    
    story = []
    
    order_no = rec.get('field-95', '')
    customer = rec.get('field-98', '')
    item_name_1 = rec.get('field-7', '')
    staff_name = rows_data[0].get('発注者', rec.get('field-100', '')) if rows_data else rec.get('field-100', '')
    today_str = date.today().strftime("%Y年%m月%d日")
    display_sub_type = "発注" if sub_type == "その他発注" else sub_type
    
    issuer_html = (
        "<b>ヤマノ印刷株式会社</b><br/>"
        "〒101-0044 千代田区鍛冶町1-6-15 TEL: 03-3253-8851<br/>"
        f"<b>担当:</b> {staff_name}"
    )
    
    item_part = f"（{item_name_1}）" if item_name_1 else ""
    dest_html = (
        f"<b>発注先:</b> <font size=10><b>{supplier_name} 御中</b></font><br/>"
        f"<b>発注番号:</b> {order_no}  <b>得意先名:</b> {customer}  {item_part}"
    )
    
    header_table_data = [
        [Paragraph(f"<b>発 注 書（{display_sub_type}）</b>", title_style), Paragraph(f"<b>発注日:</b> {today_str}", date_style)],
        [Paragraph(issuer_html, issuer_style), Paragraph(dest_html, issuer_style)]
    ]
    
    t_header = Table(header_table_data, colWidths=[215, 340])
    t_header.setStyle(TableStyle([
        ('BACKGROUND', (0,0), (-1,-1), colors.white),
        ('BOX', (0,0), (-1,-1), 1, BORDER_DARK),
        ('INNERGRID', (0,0), (-1,-1), 0.5, BORDER_LIGHT),
        ('LINEBELOW', (0,0), (-1,0), 2.0, BORDER_DARK),
        ('TOPPADDING', (0,0), (-1,-1), 4),
        ('BOTTOMPADDING', (0,0), (-1,-1), 4),
        ('LEFTPADDING', (0,0), (-1,-1), 6),
        ('RIGHTPADDING', (0,0), (-1,-1), 6),
        ('VALIGN', (0,0), (-1,-1), 'MIDDLE'),
    ]))
    story.append(t_header)
    story.append(Spacer(1, 10))

    def _pick_cell_style(val, force_center=False, force_numeric=False):
        if force_center:
            return cell_center_style
        if force_numeric or _is_numeric_value(val):
            return cell_right_style
        return cell_left_style

    table_content = []
    table_styles = [
        ('BOX', (0,0), (-1,-1), 1, BORDER_DARK),
        ('INNERGRID', (0,0), (-1,-1), 0.5, BORDER_LIGHT),
        ('BACKGROUND', (0,0), (-1,-1), colors.white),
        ('LINEBELOW', (0,0), (-1,0), 1.2, BORDER_DARK),
        ('VALIGN', (0,0), (-1,-1), 'MIDDLE'),
        ('TOPPADDING', (0,0), (-1,-1), 3),
        ('BOTTOMPADDING', (0,0), (-1,-1), 3),
        ('LEFTPADDING', (0,0), (-1,-1), 2.5),
        ('RIGHTPADDING', (0,0), (-1,-1), 2.5),
    ]

    if sub_type == "用紙発注":
        col_widths = _calc_col_widths([4, 9, 8, 6, 3, 2, 4, 3, 3, 3, 2])
        span_last_col = len(col_widths) - 1
        table_content.append([
            Paragraph("<b>用途</b>", header_cell_style), Paragraph("<b>納品先</b>", header_cell_style),
            Paragraph("<b>用紙銘柄</b>", header_cell_style), Paragraph("<b>原紙 サイズ</b>", header_cell_style),
            Paragraph("<b>斤量</b>", header_cell_style), Paragraph("<b>目</b>", header_cell_style),
            Paragraph("<b>全判枚数</b>", header_cell_style), Paragraph("<b>断裁後</b>", header_cell_style),
            Paragraph("<b>納入枚数</b>", header_cell_style), Paragraph("<b>納入日</b>", header_cell_style),
            Paragraph("<b>時間</b>", header_cell_style)
        ])
        for row in rows_data:
            n_date = str(row.get('納入日', ''))[5:]
            vals = [
                (row.get('用途', ''), False, False),
                (row.get('納品先', ''), False, False),
                (row.get('用紙銘柄', ''), False, False),
                (row.get('原紙サイズ', ''), False, False),
                (row.get('斤量', ''), False, False),
                (row.get('目', ''), False, False),
                (row.get('全判紙数', ''), False, True),
                (row.get('断裁後サイズ', ''), False, False),
                (row.get('納入枚数', ''), False, True),
                (n_date, True, False),
                (row.get('時間', ''), True, False),
            ]
            table_content.append([
                Paragraph(_fmt_bold_cell(v), _pick_cell_style(v, fc, fn))
                for v, fc, fn in vals
            ])
            r_idx = len(table_content) - 1
            table_content.append([Paragraph(f"<b>備考:</b> {row.get('備考', '')}", cell_left_style)] + [''] * span_last_col)
            table_styles.append(('SPAN', (0, r_idx + 1), (span_last_col, r_idx + 1)))
            table_styles.append(('BACKGROUND', (0, r_idx + 1), (span_last_col, r_idx + 1), colors.white))

    elif sub_type == "印刷発注":
        col_widths = _calc_col_widths([4, 8, 7, 3, 3, 2, 3, 3, 2, 3, 2, 2, 3, 2, 4, 3])
        span_last_col = len(col_widths) - 1
        table_content.append([
            Paragraph("<b>用途</b>", header_cell_style), Paragraph("<b>納品先</b>", header_cell_style),
            Paragraph("<b>用紙銘柄</b>", header_cell_style), Paragraph("<b>印刷 サイズ</b>", header_cell_style),
            Paragraph("<b>斤量</b>", header_cell_style), Paragraph("<b>目</b>", header_cell_style),
            Paragraph("<b>用紙／<br/>入数</b>", header_cell_style),
            Paragraph("<b>通数</b>", header_cell_style), Paragraph("<b>頁数</b>", header_cell_style),
            Paragraph("<b>表/裏</b>", header_cell_style), Paragraph("<b>台数</b>", header_cell_style),
            Paragraph("<b>版数</b>", header_cell_style), Paragraph("<b>納入日</b>", header_cell_style),
            Paragraph("<b>時間</b>", header_cell_style), Paragraph("<b>仕上 サイズ</b>", header_cell_style),
            Paragraph("<b>個数</b>", header_cell_style)
        ])
        for row in rows_data:
            n_date = str(row.get('納入日', ''))[5:]
            omote_ura = f"{row.get('色表','')}/{row.get('色裏','')}"
            vals = [
                (row.get('用途', ''), False, False),
                (row.get('納品先', ''), False, False),
                (row.get('用紙銘柄', ''), False, False),
                (row.get('印刷サイズ', ''), False, False),
                (row.get('斤量', ''), False, False),
                (row.get('目', ''), False, False),
                (row.get('用紙入数', ''), False, True),
                (row.get('通数', ''), False, True),
                (row.get('頁数', ''), False, True),
                (omote_ura, True, False),
                (row.get('台数', ''), False, True),
                (row.get('版数', ''), False, True),
                (n_date, True, False),
                (row.get('時間', ''), True, False),
                (row.get('仕上サイズ', ''), False, False),
                (row.get('個数', ''), False, True),
            ]
            table_content.append([
                Paragraph(_fmt_bold_cell(v), _pick_cell_style(v, fc, fn))
                for v, fc, fn in vals
            ])
            r_idx = len(table_content) - 1
            table_content.append([Paragraph(f"<b>備考:</b> {row.get('備考', '')}", cell_left_style)] + [''] * span_last_col)
            table_styles.append(('SPAN', (0, r_idx + 1), (span_last_col, r_idx + 1)))
            table_styles.append(('BACKGROUND', (0, r_idx + 1), (span_last_col, r_idx + 1), colors.white))

    elif sub_type == "製本発注":
        col_widths = _calc_col_widths([4, 9, 9, 9, 10, 4, 4, 3])
        span_last_col = len(col_widths) - 1
        table_content.append([
            Paragraph("<b>用途</b>", header_cell_style), Paragraph("<b>納品先</b>", header_cell_style),
            Paragraph("<b>製本</b>", header_cell_style), Paragraph("<b>加工</b>", header_cell_style),
            Paragraph("<b>詳細</b>", header_cell_style), Paragraph("<b>部数</b>", header_cell_style),
            Paragraph("<b>納入日</b>", header_cell_style), Paragraph("<b>時間</b>", header_cell_style)
        ])
        for row in rows_data:
            n_date = str(row.get('納入日', ''))[5:]
            vals = [
                (row.get('用途', ''), False, False),
                (row.get('納品先', ''), False, False),
                (row.get('製本', ''), False, False),
                (row.get('加工', ''), False, False),
                (row.get('詳細', ''), False, False),
                (row.get('部数', ''), False, True),
                (n_date, True, False),
                (row.get('時間', ''), True, False),
            ]
            table_content.append([
                Paragraph(_fmt_bold_cell(v), _pick_cell_style(v, fc, fn))
                for v, fc, fn in vals
            ])
            r_idx = len(table_content) - 1
            table_content.append([Paragraph(f"<b>備考:</b> {row.get('備考', '')}", cell_left_style)] + [''] * span_last_col)
            table_styles.append(('SPAN', (0, r_idx + 1), (span_last_col, r_idx + 1)))
            table_styles.append(('BACKGROUND', (0, r_idx + 1), (span_last_col, r_idx + 1), colors.white))

    elif sub_type == "その他発注":
        col_widths = _calc_col_widths([9, 4, 3, 12, 4, 4, 4])
        span_last_col = len(col_widths) - 1
        table_content.append([
            Paragraph("<b>納品先</b>", header_cell_style), Paragraph("<b>納入日</b>", header_cell_style),
            Paragraph("<b>時間</b>", header_cell_style), Paragraph("<b>依頼内容</b>", header_cell_style),
            Paragraph("<b>部数</b>", header_cell_style), Paragraph("<b>仕入単価</b>", header_cell_style),
            Paragraph("<b>合計</b>", header_cell_style)
        ])
        for row in rows_data:
            n_date = str(row.get('納入日', ''))[5:]
            vals = [
                (row.get('納品先', ''), False, False),
                (n_date, True, False),
                (row.get('時間', ''), True, False),
                (row.get('作業内容・仕様', ''), False, False),
                (row.get('数量', ''), False, True),
                (row.get('仕入単価', ''), False, True),
                (row.get('合計金額', ''), False, True),
            ]
            table_content.append([
                Paragraph(_fmt_bold_cell(v), _pick_cell_style(v, fc, fn))
                for v, fc, fn in vals
            ])
            r_idx = len(table_content) - 1
            table_content.append([Paragraph(f"<b>備考:</b> {row.get('備考', '')}", cell_left_style)] + [''] * span_last_col)
            table_styles.append(('SPAN', (0, r_idx + 1), (span_last_col, r_idx + 1)))
            table_styles.append(('BACKGROUND', (0, r_idx + 1), (span_last_col, r_idx + 1), colors.white))

    t_main = Table(table_content, colWidths=col_widths)
    t_main.setStyle(TableStyle(table_styles))
    
    story.append(t_main)
    doc.build(story)
    buffer.seek(0)
    return buffer.getvalue()

# ==========================================
# タブ構成
# ==========================================
tab_order, tab_summary = st.tabs(["📋 発注書作成・確認", "📊 期間集計（受注計上済）"])

with tab_order:
    st.subheader("📋 受注番号ごとの外注明細確認 & 発注書PDF作成")
    
    # URLクエリパラメータから受け取った受注番号を初期値にセット
    input_order_no = st.text_input(
        "受注番号（field-95）を入力してください", 
        value=url_order_no,
        placeholder="例: 26-0719 など"
    )
    
    if input_order_no:
        with st.spinner(f"受注番号 {input_order_no} のデータを取得中..."):
            record_data = fetch_record_by_order(input_order_no)
            
        if record_data:
            rec = record_data.get("record", record_data)
            st.success("✨ レコードの取得に成功しました！")
            
            order_no_val = str(rec.get('field-95', '') or '')
            customer_val = str(rec.get('field-98', '') or '')
            item1_val = str(rec.get('field-7', '') or '')
            
            col1, col2, col3, col4 = st.columns(4)
            with col1:
                st.metric("受注番号", order_no_val)
            with col2:
                st.metric("得意先名", customer_val)
            with col3:
                st.metric("品名１", item1_val)
            with col4:
                st.metric("営業担当者", rec.get('field-100', ''))
                
            st.markdown("---")
            st.markdown("### 📄 発注先ごとの発注書PDFダウンロード")
            
            target_tables = {
                "用紙発注": ("field-151", "発注先"),
                "印刷発注": ("field-162", "発注先"),
                "製本発注": ("field-153", "発注先"),
                "その他発注": ("field-155", "発注先")
            }
            
            safe_order_no = _sanitize_filename(order_no_val)
            safe_customer = _sanitize_filename(customer_val)
            item1_display = f"（{item1_val}）" if item1_val else "（）"
            
            has_supplier_data = False
            for sub_name, (f_id, supplier_key) in target_tables.items():
                raw_data = rec.get(f_id, [])
                parsed = parse_sub_table(raw_data, f_id)
                
                if parsed:
                    suppliers = {}
                    for row in parsed:
                        sup = row.get(supplier_key, "")
                        if not sup or sup in ["未指定発注先", "未指定", "未定"]:
                            continue
                        if sup not in suppliers:
                            suppliers[sup] = {"active": [], "excluded": 0}
                        if _is_ordered_done(row.get("発注済")):
                            suppliers[sup]["excluded"] += 1
                        else:
                            suppliers[sup]["active"].append(row)
                        
                    for sup_name, bucket in suppliers.items():
                        active_rows = bucket["active"]
                        excluded_count = bucket["excluded"]
                        has_supplier_data = True
                        
                        st.markdown(f"**【{sub_name}】 発注先: `{sup_name}`** （対象明細: {len(active_rows)}件）")
                        st.caption(f"{order_no_val}｜{customer_val}｜{item1_display}｜")
                        
                        if excluded_count > 0:
                            st.info(f"除外された件数が{excluded_count}件あります")
                        
                        if active_rows:
                            safe_sup = _sanitize_filename(sup_name)
                            pdf_bytes = generate_order_pdf(rec, sub_name, sup_name, active_rows)
                            st.download_button(
                                label=f"📥 【{sub_name}】 {sup_name} 宛 発注書PDFをダウンロード",
                                data=pdf_bytes,
                                file_name=f"発注書_{safe_order_no}_{safe_customer}_{sub_name}_{safe_sup}殿.pdf",
                                mime="application/pdf",
                                key=f"pdf_{f_id}_{sup_name}"
                            )
            if not has_supplier_data:
                st.info("ℹ️ この受注番号には有効な発注先が指定された外発注明細データが登録されていません。")
        else:
            st.error(f"❌ 受注番号「{input_order_no}」に一致するレコードが見つかりませんでした。")

with tab_summary:
    st.subheader("📊 外発注の期間集計（進捗区分：計上済）")
    st.info("💡 指定した期間をサーバーにクエリとして投げることで、タイムアウトを防ぎながら高速に集計します。")
    
    col_f1, col_f2, col_f3 = st.columns([2, 2, 3])
    with col_f1:
        start_date = st.date_input("開始日（期間指定）", value=date.today().replace(day=1))
    with col_f2:
        end_date = st.date_input("終了日（期間指定）", value=date.today())
    with col_f3:
        st.markdown("<br>", unsafe_allow_html=True)
        run_summary = st.button("🔄 「計上済」データを集計実行", type="primary")
        
    if run_summary:
        with st.spinner("サーバーからデータを取得・集計中..."):
            start_str = start_date.strftime("%Y-%m-%d") if start_date else None
            end_str = end_date.strftime("%Y-%m-%d") if end_date else None
            
            all_records = fetch_records_with_date_query(start_d=start_str, end_d=end_str, limit_count=500)
            
            if all_records:
                lists_by_type = {
                    "用紙": [],
                    "印刷": [],
                    "製本": [],
                    "その他": []
                }
                
                target_map = [
                    ("用紙", "field-151"),
                    ("印刷", "field-162"),
                    ("製本", "field-153"),
                    ("その他", "field-155")
                ]
                
                for item in all_records:
                    rec = item.get("record", item)
                    
                    progress_status = rec.get('field-114', '')
                    is_keijou = False
                    if isinstance(progress_status, list):
                        if "計上済" in progress_status:
                            is_keijou = True
                    elif str(progress_status).strip() == "計上済":
                        is_keijou = True
                    
                    if not is_keijou:
                        continue
                        
                    order_no = rec.get('field-95', '')
                    customer = rec.get('field-98', '')
                    staff = rec.get('field-100', '')
                    
                    for label, f_id in target_map:
                        raw_details = rec.get(f_id, [])
                        parsed_details = parse_sub_table(raw_details, f_id)
                        for d in parsed_details:
                            delivery_date_str = d.get("納入日", "")
                            
                            if start_date or end_date:
                                if not delivery_date_str:
                                    continue
                                try:
                                    d_date = datetime.strptime(str(delivery_date_str)[:10], "%Y-%m-%d").date()
                                    if start_date and d_date < start_date:
                                        continue
                                    if end_date and d_date > end_date:
                                        continue
                                except ValueError:
                                    continue
                            
                            supplier = d.get("発注先", "未指定")
                            if not supplier or supplier in ["未指定発注先", "未指定", "未定"]:
                                supplier = "未指定"
                                
                            base_row = {
                                "受注番号": order_no,
                                "得意先名": customer,
                                "営業担当": staff,
                                "発注先": supplier,
                                "納入日": delivery_date_str,
                            }
                            
                            if label == "用紙":
                                base_row.update({
                                    "用途": d.get("用途", ""), "納品先": d.get("納品先", ""),
                                    "用紙銘柄": d.get("用紙銘柄", ""), "原紙サイズ": d.get("原紙サイズ", ""),
                                    "斤量": d.get("斤量", ""), "目": d.get("目", ""),
                                    "全判紙数": d.get("全判紙数", ""), "断裁後サイズ": d.get("断裁後サイズ", ""),
                                    "納入枚数": d.get("納入枚数", ""), "時間": d.get("時間", ""), "備考": d.get("備考", "")
                                })
                            elif label == "印刷":
                                base_row.update({
                                    "用途": d.get("用途", ""), "納品先": d.get("納品先", ""),
                                    "用紙銘柄": d.get("用紙銘柄", ""), "印刷サイズ": d.get("印刷サイズ", ""),
                                    "斤量": d.get("斤量", ""), "目": d.get("目", ""),
                                    "用紙入数": d.get("用紙入数", ""),
                                    "通数": d.get("通数", ""), "頁数": d.get("頁数", ""),
                                    "色表": d.get("色表", ""), "色裏": d.get("色裏", ""),
                                    "台数": d.get("台数", ""), "版数": d.get("版数", ""),
                                    "仕上サイズ": d.get("仕上サイズ", ""), "個数": d.get("個数", ""),
                                    "時間": d.get("時間", ""), "備考": d.get("備考", "")
                                })
                            elif label == "製本":
                                base_row.update({
                                    "用途": d.get("用途", ""), "納品先": d.get("納品先", ""),
                                    "製本": d.get("製本", ""), "加工": d.get("加工", ""),
                                    "詳細": d.get("詳細", ""), "部数": d.get("部数", ""),
                                    "時間": d.get("時間", ""), "備考": d.get("備考", "")
                                })
                            elif label == "その他":
                                base_row.update({
                                    "納品先": d.get("納品先", ""), "数量": d.get("数量", ""),
                                    "仕入単価": d.get("仕入単価", ""), "合計金額": d.get("合計金額", ""),
                                    "時間": d.get("時間", ""), "作業内容・仕様": d.get("作業内容・仕様", ""),
                                    "備考": d.get("備考", "")
                                })
                                
                            lists_by_type[label].append(base_row)
                
                st.markdown("---")
                excel_bytes = generate_excel_download(lists_by_type, start_str, end_str)
                st.download_button(
                    label="📥 【計上済・期間集計】全明細Excelファイル一括ダウンロード (.xlsx)",
                    data=excel_bytes,
                    file_name=f"外発注集計_{start_str}〜{end_str}.xlsx",
                    mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    type="primary"
                )
                st.markdown("---")
                
                t_paper, t_print, t_book, t_other = st.tabs(["📄 用紙発注", "🖨️ 印刷発注", "📚 製本発注", "📦 その他発注"])
                
                with t_paper:
                    df_p = pd.DataFrame(lists_by_type["用紙"])
                    if not df_p.empty:
                        st.success(f"用紙発注: {len(df_p)}件")
                        st.dataframe(df_p, use_container_width=True)
                    else:
                        st.info("該当する用紙発注データはありません。")
                        
                with t_print:
                    df_pr = pd.DataFrame(lists_by_type["印刷"])
                    if not df_pr.empty:
                        st.success(f"印刷発注: {len(df_pr)}件")
                        st.dataframe(df_pr, use_container_width=True)
                    else:
                        st.info("該当する印刷発注データはありません。")
                        
                with t_book:
                    df_b = pd.DataFrame(lists_by_type["製本"])
                    if not df_b.empty:
                        st.success(f"製本発注: {len(df_b)}件")
                        st.dataframe(df_b, use_container_width=True)
                    else:
                        st.info("該当する製本発注データはありません。")
                        
                with t_other:
                    df_o = pd.DataFrame(lists_by_type["その他"])
                    if not df_o.empty:
                        st.success(f"その他発注: {len(df_o)}件")
                        st.dataframe(df_o, use_container_width=True)
                    else:
                        st.info("該当するその他発注データはありません。")
                        
            else:
                st.error("❌ レコードの取得に失敗しました。タイムアウトまたはAPI接続をご確認ください。")