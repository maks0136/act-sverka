"""Расчёт сальдо ОСВ внутри рабочего кабинета."""

import io
import logging

import pandas as pd
import streamlit as st

from sverka_history import DATABASE_ERRORS

logger = logging.getLogger(__name__)


def detect_account(file):
    try:
        df_raw = pd.read_excel(file, header=None, nrows=10)
    except Exception:
        return None
    for _, row in df_raw.iterrows():
        for val in row:
            if isinstance(val, str):
                if "62.01" in val:
                    return "62.01"
                if "62.02" in val:
                    return "62.02"
    return None


def find_header_row(df_raw, search_string="Контрагенты"):
    for i, row in df_raw.iterrows():
        for val in row:
            if isinstance(val, str) and search_string.lower() in val.lower():
                return i
    return None


def parse_osv(file, sum_col_index, account_name):
    try:
        file.seek(0)
        df_raw = pd.read_excel(file, header=None)
    except Exception as e:
        st.error(f"Ошибка чтения файла {account_name}: {e}")
        return None

    header_row = find_header_row(df_raw, "Контрагенты")
    if header_row is None:
        st.error(f"В файле {account_name} не найден заголовок с 'Контрагенты'")
        st.write("Первые 15 строк файла (для диагностики):")
        st.dataframe(df_raw.head(15))
        return None

    header_values = df_raw.iloc[header_row]
    col_contractor = None
    for idx, val in enumerate(header_values):
        if isinstance(val, str) and "контрагенты" in val.lower():
            col_contractor = idx
            break
    if col_contractor is None:
        col_contractor = 1

    data = []
    for i in range(header_row + 1, len(df_raw)):
        row = df_raw.iloc[i]
        if pd.isna(row[col_contractor]) or str(row[col_contractor]).strip() == "":
            continue
        if isinstance(row[col_contractor], str) and row[col_contractor].strip() in ("Итого", "Итого:", "ИТОГО"):
            continue
        if not pd.isna(row[0]) and isinstance(row[0], str) and ("62.01" in row[0] or "62.02" in row[0]):
            continue

        contractor = str(row[col_contractor]).strip()
        amount = row[sum_col_index]
        if pd.isna(amount):
            amount = 0.0
        else:
            try:
                amount = float(amount)
            except Exception:
                amount = 0.0
        data.append([contractor, amount])

    if not data:
        st.warning(f"В файле {account_name} не найдено данных после заголовка.")
        return pd.DataFrame(columns=["Контрагент", "Сумма"])

    df = pd.DataFrame(data, columns=["Контрагент", "Сумма"])
    df = df.groupby("Контрагент", as_index=False).sum()
    return df


def reset_report():
    st.session_state.pop("osv_report", None)


def calculate_report(file_62_01, file_62_02):
    if file_62_01 is None or file_62_02 is None:
        st.warning("Сначала загрузите оба файла. Даже бухгалтерская магия без них бессильна 🙂")
        return

    account1 = detect_account(file_62_01)
    account2 = detect_account(file_62_02)
    if account1 != "62.01" or account2 != "62.02":
        st.error("Неверный порядок загрузки файлов!")
        st.warning(
            f"Загрузите **62.01** в левое поле, а **62.02** — в правое.\n"
            f"Сейчас: первый файл — **{account1 or 'неизвестно'}**, второй — **{account2 or 'неизвестно'}**."
        )
        return

    with st.spinner("Считаем сальдо и ищем, кто кому должен…"):
        df_01 = parse_osv(file_62_01, sum_col_index=5, account_name="62.01")
        df_02 = parse_osv(file_62_02, sum_col_index=6, account_name="62.02")

    if df_01 is None or df_02 is None:
        return
    if df_01.empty or df_02.empty:
        st.warning("Один из файлов не содержит данных. Проверьте структуру.")
        return

    merged = pd.merge(df_01, df_02, on="Контрагент", how="outer", suffixes=("_62.01", "_62.02"))
    merged.fillna(0, inplace=True)
    merged["Результат"] = merged["Сумма_62.01"] - merged["Сумма_62.02"]

    def get_status(value):
        if value > 0:
            return "Долг клиента"
        elif value < 0:
            return "Аванс/переплата"
        return "0"

    merged["Состояние"] = merged["Результат"].apply(get_status)
    result = merged[["Контрагент", "Сумма_62.01", "Сумма_62.02", "Результат", "Состояние"]]
    result.columns = ["Контрагент", "62.01_Дт_кон", "62.02_Кт_кон", "Результат", "Состояние"]

    output = io.BytesIO()
    with pd.ExcelWriter(output, engine="openpyxl") as writer:
        result.to_excel(writer, index=False, sheet_name="Результат")
    return output.getvalue()


def render_osv(history, total):
    st.header("Калькулятор ОСВ")
    st.caption("Конечный дебет 62.01 минус конечный кредит 62.02 по каждому контрагенту.")
    counter = st.empty()
    counter.metric("Всего расчётов ОСВ", total)
    col1, col2 = st.columns(2, gap="medium")
    with col1:
        file_62_01 = st.file_uploader("📁 ОСВ по счёту 62.01 — дебет конечный", type=["xlsx", "xls"], key="62_01", on_change=reset_report)
    with col2:
        file_62_02 = st.file_uploader("📁 ОСВ по счёту 62.02 — кредит конечный", type=["xlsx", "xls"], key="62_02", on_change=reset_report)

    st.caption("Поддерживаются Excel-файлы .xlsx и .xls. Для старых .xls требуется библиотека xlrd.")
    calculate = st.button("🧮 Рассчитать сальдо", type="primary", width="stretch")

    if calculate:
        report = calculate_report(file_62_01, file_62_02)
        if report is not None:
            try:
                total = history.count_osv_report()
            except DATABASE_ERRORS:
                logger.exception("Could not count the OSV report")
                st.error("Не удалось сохранить расчёт. Попробуйте ещё раз.")
            else:
                st.session_state["osv_report"] = report
                counter.metric("Всего расчётов ОСВ", total)

    if report := st.session_state.get("osv_report"):
        st.success("Отчёт готов")
        st.download_button(
            label="Скачать Excel",
            data=report,
            file_name="result_62.01_minus_62.02.xlsx",
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            on_click="ignore",
            width="stretch",
        )
