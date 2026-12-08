import os
import re
import time
from selenium import webdriver
from selenium.common.exceptions import (
    ElementClickInterceptedException,
    ElementNotInteractableException,
    TimeoutException,
)
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait
from webdriver_manager.chrome import ChromeDriverManager

TIMER_EL = 20
FORM_URL = "https://mirsud.tatarstan.ru"

SCRIPT_TYPE_MAP = {
    "202.01": ("Гражданское (ГПК РФ)", "Заявление"),
    "201.02": ("Гражданское (ГПК РФ)", "Исковое заявление"),
    "216.01": ("Гражданское (ГПК РФ)", "Заявление о выдаче исполнительного листа"),
}

COURT_CODE_MAP = {
    "16MS0001": "Судебный участок № 1 по Авиастроительному судебному району г. Казани (Авиастроительный район г. Казани)",
}


# ==================== ПАРСЕРЫ ДАННЫХ ====================
def parse_address(raw_addr, fallback_index=""):
    res = {
        "index": fallback_index,
        "region": "",
        "district": "",
        "city": "",
        "street": "",
        "house": "",
        "building": "",
        "structure": "",
        "office": "",
        "postbox": "",
    }
    if not raw_addr:
        return res

    m_idx = re.search(r"\b(\d{6})\b", raw_addr)
    if m_idx:
        res["index"] = m_idx.group(1)

    m_pb = re.search(r"а/я\s*(\d+)", raw_addr, re.I)
    if m_pb:
        res["postbox"] = m_pb.group(1)

    parts = [p.strip() for p in raw_addr.split(",") if p.strip()]
    for p in parts:
        pl = p.lower()
        if re.fullmatch(r"\d{6}", p) or "а/я" in pl:
            continue
        elif any(k in pl for k in ["республика", "респ", "обл", "край", "ао"]):
            m_combo = re.match(
                r"^(.*?(?:республика|область|обл\.?|край))\s+([А-ЯЁA-Zа-яёa-z\-]+)$",
                p,
                re.I,
            )
            if m_combo and not res["city"]:
                res["region"] = m_combo.group(1).strip()
                res["city"] = m_combo.group(2).strip()
            else:
                res["region"] = re.sub(
                    r"^(?:обл\.?|область|респ\.?)\s*", "", p, flags=re.I
                ).strip()
        elif "р-н" in pl or "район" in pl:
            res["district"] = re.sub(
                r"^(?:р-н|район)\s*", "", p, flags=re.I
            ).strip()
        elif re.match(r"^(?:г\.?|город|пгт|с\.?|д\.?|пос\.?)\s+", pl) or (
                not res["city"]
                and not any(k in pl for k in ["ул", "пер", "пр-т", "д.", "дом", "кв", "оф"])
        ):
            res["city"] = re.sub(
                r"^(?:г\.?|город|пгт\.?|с\.?|пос\.?)\s*", "", p, flags=re.I
            ).strip()
        elif any(
                k in pl
                for k in [
                    "ул.",
                    "ул ",
                    "улица",
                    "пер.",
                    "переулок",
                    "пр-т",
                    "проспект",
                    "б-р",
                    "бульвар",
                    "ш.",
                    "шоссе",
                ]
        ):
            res["street"] = re.sub(
                r"^(?:ул\.?|улица|пер\.?|переулок|пр-т\.?|проспект)\s*",
                "",
                p,
                flags=re.I,
            ).strip()
        elif re.match(r"^(?:д\.?|дом)\s*", pl):
            res["house"] = re.sub(r"^(?:д\.?|дом)\s*", "", p, flags=re.I).strip()
        elif re.match(r"^(?:корп\.?|корпус|к\.)\s*", pl):
            res["building"] = re.sub(
                r"^(?:корп\.?|корпус|к\.)\s*", "", p, flags=re.I
            ).strip()
        elif re.match(r"^(?:стр\.?|строение)\s*", pl):
            res["structure"] = re.sub(
                r"^(?:стр\.?|строение)\s*", "", p, flags=re.I
            ).strip()
        elif re.match(r"^(?:кв\.?|квартира|оф\.?|офис|пом\.?)\s*", pl):
            res["office"] = re.sub(
                r"^(?:кв\.?|квартира|оф\.?|офис|пом\.?)\s*", "", p, flags=re.I
            ).strip()
    return res


def parse_passport(raw_pass):
    res = {"series": "", "number": "", "date": "", "issued_by": ""}
    if not raw_pass:
        return res
    m_sn = re.search(r"(\d{4})\s*[№N]?\s*(\d{6})", raw_pass)
    if m_sn:
        res["series"], res["number"] = m_sn.group(1), m_sn.group(2)
        rest = raw_pass[m_sn.end():].strip()
    else:
        rest = raw_pass

    m_dt = re.search(r"(\d{2}\.\d{2}\.\d{4})", rest)
    if m_dt:
        res["date"] = m_dt.group(1)
        rest = rest.replace(m_dt.group(1), "").strip()
    res["issued_by"] = rest.strip(" .")
    return res


# ==================== ЛОКАТОРЫ И БАЗОВЫЕ ОПЕРАЦИИ ====================
class MirsudLocators:
    FORM_CONTAINER = (By.CSS_SELECTOR, ".form-container")
    ADD_DOC_LINK = (By.XPATH, "//a[contains(@href, '/lk/docs/add')]")
    RADIO_OPTIONS = (By.CSS_SELECTOR, "span.form-radiobutton")

    APPLICANT_SCOPE = (
        By.XPATH,
        "//h2[normalize-space()='Заявитель']/ancestor::div[contains(@class,'claim-applicants')][1]",
    )
    PARTICIPANT_SCOPE = (
        By.XPATH,
        "//h2[contains(@class,'withe_desc')][contains(normalize-space(),'Участники') or contains(normalize-space(),'Должник')]"
        "/ancestor::div[contains(@class,'claim-applicants') or contains(@class,'dashboardb_blockstyle')][1]",
    )


    COURT_COMBO = "vs1__combobox"
    PROD_COMBO = "vs2__combobox"
    DOC_TYPE_COMBO = "vs3__combobox"

    @staticmethod
    def wrapper_by_label(label_text):
        return (
            By.XPATH,
            f".//label[contains(normalize-space(.), '{label_text}')]"
            f"/ancestor::div[contains(@class,'fild_wrapper')][1]",
        )

    @staticmethod
    def checkbox_by_label(label_text):
        return (
            By.XPATH,
            f".//label[contains(normalize-space(.), '{label_text}')]"
            f"/preceding-sibling::input[@type='checkbox'][1]",
        )

    @staticmethod
    def address_block(heading):
        return (
            By.XPATH,
            f".//h2[contains(normalize-space(.), '{heading}')]"
            f"/ancestor::div[contains(@class,'address_block') or contains(@class,'dashboardb_blockstyle')][1]",
        )

    @staticmethod
    def file_input_by_heading(heading):
        return (
            By.XPATH,
            f"//h2[contains(normalize-space(.), '{heading}')]/following::input[@type='file'][1]",
        )



class SeleniumOperations:
    def __init__(self, driver):
        self.driver = driver

    def open(self, url):
        self.driver.get(url)

    def scroll_to(self, element):
        self.driver.execute_script(
            "arguments[0].scrollIntoView({block:'center'});", element
        )
        time.sleep(0.15)

    def wait_present(self, locator, timer=TIMER_EL, parent=None):
        return self._wait(EC.presence_of_element_located(locator), timer, parent)

    def wait_visible(self, locator, timer=TIMER_EL, parent=None):
        return self._wait(EC.visibility_of_element_located(locator), timer, parent)

    def wait_clickable(self, locator, timer=TIMER_EL, parent=None):
        return self._wait(EC.element_to_be_clickable(locator), timer, parent)

    def wait_all(self, locator, timer=TIMER_EL, parent=None):
        return self._wait(EC.presence_of_all_elements_located(locator), timer, parent)

    def _wait(self, condition, timer, parent=None):
        try:
            base = self.driver if parent is None else parent
            return WebDriverWait(base, timer).until(condition)
        except TimeoutException:
            return False

    def only_click(self, element, js_script=False):
        self.scroll_to(element)
        if not js_script:
            try:
                element.click()
                return
            except (ElementClickInterceptedException, ElementNotInteractableException):
                pass
        self.driver.execute_script("arguments[0].click()", element)

    def click(self, locator, timer=TIMER_EL, js_script=False, parent=None):
        element = self.wait_clickable(locator, timer, parent)
        if not element:
            return False
        self.only_click(element, js_script)
        return True

    def wait_gone(self, element):
        WebDriverWait(self.driver, TIMER_EL).until(EC.staleness_of(element))

    def enter_text(self, locator, text, timer=TIMER_EL, clear=True, parent=None):
        element = self.wait_visible(locator, timer, parent)
        if not element:
            return False
        self.scroll_to(element)
        if clear:
            element.clear()
        element.send_keys(str(text))
        return True

    def set_date_js(self, element, value):
        self.scroll_to(element)
        self.driver.execute_script(
            """
            const el = arguments[0], v = arguments[1];
            el.removeAttribute('readonly');
            el.value = v;
            el.dispatchEvent(new Event('input', {bubbles: true}));
            el.dispatchEvent(new Event('change', {bubbles: true}));
            el.dispatchEvent(new Event('blur', {bubbles: true}));
            """,
            element,
            value,
        )
        time.sleep(0.25)


# ==================== PAGE OBJECT ФОРМЫ МИРСУДА ====================
class MirsudForm:
    def __init__(self, driver):
        self._browser = SeleniumOperations(driver)
        self.loc = MirsudLocators

    def fill_text_by_label(self, label_text, value, scope=None, timer=5):
        if not value:
            return False
        wrapper = self._browser.wait_present(
            self.loc.wrapper_by_label(label_text), timer=timer, parent=scope
        )
        if not wrapper:
            print(f"  ⚠️ Не найдено поле '{label_text}'")
            return False
        return self._browser.enter_text(
            (By.CSS_SELECTOR, "input[type='text']"),
            value,
            timer=timer,
            clear=True,
            parent=wrapper,
        )

    def fill_date_by_label(self, label_text, value, scope=None, timer=5):
        if not value:
            return False
        wrapper = self._browser.wait_present(
            self.loc.wrapper_by_label(label_text), timer=timer, parent=scope
        )
        if not wrapper:
            print(f"  ⚠️ Не найдено поле даты '{label_text}'")
            return False
        inp = self._browser.wait_present(
            (By.CSS_SELECTOR, "input.mx-input, input[type='text']"),
            timer=timer,
            parent=wrapper,
        )
        if not inp:
            return False
        self._browser.set_date_js(inp, value)
        return True

    def check_by_label(self, label_text, scope=None, timer=3):
        cb = self._browser.wait_present(
            self.loc.checkbox_by_label(label_text), timer=timer, parent=scope
        )
        if cb and not cb.is_selected():
            self._browser.only_click(cb, js_script=True)
            time.sleep(0.25)
            return True
        return False

    def select_radio(self, text):
        radios = self._browser.wait_all(self.loc.RADIO_OPTIONS, timer=10) or []
        for s in radios:
            if text.lower() in s.text.lower():
                box = s.find_element(By.CSS_SELECTOR, ".radiobox_custom")
                self._browser.only_click(box)
                time.sleep(0.5)
                return True
        return False

    def select_vue(self, combobox_id, text, searchable=False, exact=False):
        combo = self._browser.wait_clickable((By.ID, combobox_id), timer=15)
        if not combo:
            raise Exception(f"Селект {combobox_id} не стал кликабельным")
        if searchable:
            search_inp = combo.find_element(By.CSS_SELECTOR, "input.vs__search")
            self._browser.only_click(search_inp)
            time.sleep(0.25)
            search_inp.send_keys(text)
            time.sleep(1.2)
        else:
            self._browser.only_click(combo)
            time.sleep(0.5)
        lb_id = combobox_id.replace("combobox", "listbox")
        lb = self._browser.wait_visible((By.ID, lb_id), timer=10)
        if not lb:
            raise Exception(f"Список {lb_id} не открылся")
        items = lb.find_elements(By.CSS_SELECTOR, "li")
        available = []
        for li in items:
            try:
                chosen_text = li.text.strip()
                available.append(chosen_text)
                matched = (
                    chosen_text.lower() == text.lower()
                    if exact
                    else text.lower() in chosen_text.lower()
                )
                if matched:
                    self._browser.only_click(li)
                    time.sleep(0.5)
                    return chosen_text
            except Exception:

                continue
        raise Exception(f"'{text}' не найдено в {combobox_id}. Доступные: {available}")

    def select_vue_by_label(self, label_text, value_text, scope=None, searchable=False):
        wrapper = self._browser.wait_present(
            self.loc.wrapper_by_label(label_text), timer=10, parent=scope
        )
        if not wrapper:
            raise Exception(f"Обёртка для селекта '{label_text}' не найдена")
        v_select = wrapper.find_element(By.CSS_SELECTOR, "div.v-select")
        WebDriverWait(self._browser.driver, 15).until(
            lambda d: "vs--disabled" not in v_select.get_attribute("class")
        )
        combo = v_select.find_element(By.CSS_SELECTOR, "div.vs__dropdown-toggle")
        return self.select_vue(combo.get_attribute("id"), value_text, searchable=searchable)

    def wait_vue_enabled(self, combobox_id):
        xpath = f"//div[contains(@class,'v-select')][.//div[@id='{combobox_id}']]"
        WebDriverWait(self._browser.driver, 15).until(
            lambda d: "vs--disabled"
                      not in d.find_element(By.XPATH, xpath).get_attribute("class")
        )
        time.sleep(0.4)

    def fill_address(self, block, a):
        if a.get("index"):
            self.fill_text_by_label("Индекс", a["index"], scope=block)
        if a.get("region"):
            self.fill_text_by_label("Регион", a["region"], scope=block)
        if a.get("district"):
            self.fill_text_by_label("Район", a["district"], scope=block)
        if a.get("city"):
            self.fill_text_by_label("Населенный пункт", a["city"], scope=block)
        if a.get("street"):
            self.fill_text_by_label("Улица", a["street"], scope=block)
        if a.get("house"):
            self.fill_text_by_label("Дом", a["house"], scope=block)
        else:
            self.check_by_label("нет дома", scope=block)
        if a.get("building"):
            self.fill_text_by_label("Корпус", a["building"], scope=block)
        if a.get("structure"):
            self.fill_text_by_label("Строение", a["structure"], scope=block)
        if a.get("office"):
            self.fill_text_by_label("Офис", a["office"], scope=block)
        else:
            self.check_by_label("нет офиса", scope=block)
        if a.get("postbox"):
            exact_addr_wrapper = self._browser.wait_present(
                (
                    By.XPATH,
                    ".//label[normalize-space(.)='Адрес']"
                    "/ancestor::div[contains(@class,'fild_wrapper')][1]",
                ),
                timer=3,
                parent=block,
            )
            if exact_addr_wrapper:
                self._browser.enter_text(
                    (By.CSS_SELECTOR, "input[type='text']"),
                    f"а/я {a['postbox']}",
                    clear=True,
                    parent=exact_addr_wrapper,
                )


    def upload_file_items(self, heading, file_items):
        for i, item in enumerate(file_items, 1):
            p = item.get("file_path")
            if not p or not os.path.exists(p):
                print(f"  ⚠️ Файл не найден: {p}")
                continue
            inp = self._browser.wait_present(
                self.loc.file_input_by_heading(heading), timer=10
            )
            if not inp:
                print(f"  ⚠️ Поле загрузки '{heading}' не найдено")
                continue
            self._browser.scroll_to(inp)
            try:
                inp.send_keys(os.path.abspath(p))
            except Exception:
                self._browser.driver.execute_script(
                    "arguments[0].style.display='block';arguments[0].style.visibility='visible';",
                    inp,
                )
                inp.send_keys(os.path.abspath(p))
            time.sleep(1.8)
            print(f"  ✓ [{heading}] {i}: {os.path.basename(p)}")

    def fill_person_block(self, person_data, scope):
        self.select_vue_by_label("Тип субъекта", person_data["type"], scope=scope)
        time.sleep(1.2)
        self.fill_text_by_label("Фамилия", person_data.get("lastname"), scope=scope)
        self.fill_text_by_label("Имя", person_data.get("firstname"), scope=scope)
        self.fill_text_by_label("Отчество", person_data.get("secondname"), scope=scope)
        if person_data.get("birthdate"):
            self.fill_date_by_label("Дата рождения", person_data["birthdate"], scope=scope)
        if person_data.get("place_birth"):
            self.fill_text_by_label("Место рождения", person_data["place_birth"], scope=scope)
        if person_data.get("gender"):
            g_label = "Женский" if person_data["gender"].upper() == "Ж" else "Мужской"
            try:
                self.select_vue_by_label("Пол", g_label, scope=scope)
            except Exception:
                pass
        self.fill_text_by_label("ИНН", person_data.get("inn"), scope=scope)
        self.fill_text_by_label("ОГРНИП", person_data.get("ogrnip"), scope=scope)
        self.fill_text_by_label("Номер мобильного телефона", person_data.get("phone"), scope=scope)
        self.fill_text_by_label("Адрес электронной почты", person_data.get("email"), scope=scope)
        if person_data.get("passport"):
            p_info = parse_passport(person_data["passport"])
            self.fill_text_by_label("Серия", p_info["series"], scope=scope)
            self.fill_text_by_label("Номер", p_info["number"], scope=scope)
            self.fill_date_by_label("Дата выдачи", p_info["date"], scope=scope)
            self.fill_text_by_label("Кем выдан", p_info["issued_by"], scope=scope)

        addr_dict = parse_address(
            person_data.get("legal_address") or person_data.get("address"),
            fallback_index=person_data.get("legal_index") or person_data.get("index", ""),
        )
        reg_block = self._browser.wait_present(
            self.loc.address_block("Адрес регистрации"), timer=2, parent=scope
        )
        if reg_block:
            self.fill_address(reg_block, addr_dict)
            self.check_by_label("такой же, как адрес регистрации", scope=scope)
        else:
            self.fill_address(scope, addr_dict)

    def submit_from_info(self, info_data):
        collector = info_data["collector"][0]
        is_self = collector.get("applicant_is_sender") == 1

        # 1. Способ обращения
        if is_self:
            print("→ Режим: лично")
            self.select_radio("Лично")
        else:
            print("→ Режим: представитель")
            self.select_radio("Я являюсь представителем")

        # 2. Заявитель (Взыскатель)
        applicant_scope = self._browser.wait_present(self.loc.APPLICANT_SCOPE, timer=10)
        print(f"→ Заявитель: {collector['type']}")
        self.fill_person_block(collector, applicant_scope)

        # 3. Участок, Производство, Тип документа
        raw_code = info_data.get("court_code", "")
        court_query = (
                COURT_CODE_MAP.get(raw_code) or info_data.get("court_name") or raw_code
        )
        print(f"→ Участок: {court_query}")
        self.select_vue(self.loc.COURT_COMBO, court_query, searchable=True)

        production_name, doc_type_name = SCRIPT_TYPE_MAP[info_data["scriptType"]]

        self.wait_vue_enabled(self.loc.PROD_COMBO)
        print(f"→ Производство: {production_name}")
        self.select_vue(self.loc.PROD_COMBO, production_name)

        self.wait_vue_enabled(self.loc.DOC_TYPE_COMBO)
        print(f"→ Тип документа: {doc_type_name}")
        self.select_vue(self.loc.DOC_TYPE_COMBO, doc_type_name, exact=True)
        time.sleep(1.5)


        # 4. Участники процесса (Должник), если блок реально отображается на странице
        if info_data.get("participant"):
            part_scope = self._browser.wait_visible(self.loc.PARTICIPANT_SCOPE, timer=2)
            if part_scope:
                try:
                    print("→ Заполнение участника (Должник)")
                    debtor = info_data["participant"][0]
                    if debtor.get("procStatus"):
                        self.select_vue_by_label(
                            "Процессуальный статус", debtor["procStatus"], scope=part_scope
                        )
                    self.fill_person_block(debtor, part_scope)
                except Exception as e:
                    print(f"ℹ️ Блок участников пропущен: {e}")
            else:
                print("ℹ️ Блок 'Участники/Должник' для данного типа документа не требуется")




        # 5. Документы и госпошлина
        print("→ Загрузка документов")
        if not is_self and info_data.get("court_attorney_file_name"):
            self.upload_file_items(
                "Документ, подтверждающий полномочия представителя",
                [info_data["court_attorney_file_name"]],
            )
        if info_data.get("request"):
            self.upload_file_items("Суть заявления", [info_data["request"]])
        if info_data.get("files"):
            self.upload_file_items("Приложения к заявлению", info_data["files"])
        if info_data.get("payment_order"):
            self.upload_file_items(
                "Квитанция об оплате госпошлины", [info_data["payment_order"]]
            )


# ==================== ТОЧКА ВХОДА ====================
if __name__ == "__main__":
    info = {
        "requestId": "313079",
        "scriptType": "202.01",
        "collector": [
            {
                "address": "427960, УДМУРТСКАЯ РЕСПУБЛИКА САРАПУЛ, а/я 83",
                "index": "427960",
                "type": "Индивидуальный предприниматель",
                "ogrnip": "1111111",
                "gender": "Ж",
                "lastname": "Иванова",
                "firstname": "Арина",
                "secondname": "Алексеевна",
                "inn": "182703368130",
                "legal_address": "427960, УДМУРТСКАЯ РЕСПУБЛИКА САРАПУЛ, а/я 83",
                "email": "5656@mail.ru",
                "phone": "+7961115520",
                "applicant_is_sender": 0,
            }
        ],
        "participant": [
            {
                "type": "Физическое лицо",
                "procStatus": "Должник",
                "lastname": "Mишина",
                "firstname": "Анастасия",
                "secondname": "Александровна",
                "gender": "ж",
                "place_birth": "Саратовская обл, г Пугачев",
                "inn": "644508955344",
                "legal_index": "413722",
                "legal_address": "413722, обл. Саратовская, г. Пугачев, ул. Кутякова, д. 5, кв. 63",
                "passport": "6115 №255107ГУ МВД РОССИИ ПО САРАТОВСКОЙ ОБЛ.14.05.2010",
                "birthdate": "27.08.1999",
            }
        ],
        "court_code": "16MS0001",
        "files": [
            {"doc_name": "Договор цессии 3л", "file_path": "file-03.pdf"},
            {"doc_name": "Копия документов кредитного досье 4л", "file_path": "file-04.pdf"},
            {"doc_name": "Заявление о предоставлении займа 2л", "file_path": "file-05.pdf"},
        ],
        "tax_free": 1,
        "payment_order": {
            "doc_name": "Документ, свидетельствующий об освобождении от уплаты госпошлины 3л",
            "file_path": "file-06.pdf",
        },
        "court_attorney_file_name": {
            "doc_name": "Копия доверенности представителя 3л",
            "file_path": "file-05.pdf",
        },
        "request": {
            "doc_name": "Заявление 3л",
            "file_path": "file-03.pdf",
        },
    }

    opts = Options()
    opts.add_argument("--start-maximized")
    opts.add_experimental_option("detach", True)
    driver = webdriver.Chrome(
        service=Service(ChromeDriverManager().install()), options=opts
    )
    browser = SeleniumOperations(driver)
    form = MirsudForm(driver)

    try:
        browser.open(FORM_URL)
        input(
            ">>> Войдите через Госуслуги и дождитесь открытия формы подачи документа, затем нажмите Enter... "
        )
        driver.switch_to.window(driver.window_handles[-1])

        if "/lk/docs/add" not in driver.current_url:
            if not browser.click(MirsudLocators.ADD_DOC_LINK, timer=10):
                browser.open(FORM_URL)

        if not browser.wait_present(MirsudLocators.FORM_CONTAINER, timer=60):
            raise Exception("Не удалось дождаться загрузки формы")

        print("✓ Форма загружена")
        form.submit_from_info(info)
        print("✓ Заполнение завершено!")

    except Exception as e:
        print(f"\n❌ Ошибка во время выполнения: {e}")
        raise
    finally:
        input(
            "\n>>> Браузер оставлен открытым для проверки. Нажмите Enter, чтобы закрыть его... "
        )
        driver.quit()