// Проверка JS-логики дашборда в jsdom против ЖИВОГО сервера (это не настоящий браузер:
// вёрстка и графики Chart.js не проверяются). Меняет данные, в конце делает /api/reset.
// Запуск: python seed.py && uvicorn app.main:app --port 8123 &  затем  cd tests/ui && npm install && BASE=http://127.0.0.1:8123 node ui_check.js
const { JSDOM } = require("jsdom");
const BASE = process.env.BASE || "http://127.0.0.1:8123";
const sleep = ms => new Promise(r => setTimeout(r, ms));
const results = []; const check = (name, ok, extra="") => { results.push(ok); console.log((ok ? "PASS " : "FAIL ") + name + (ok ? "" : "  -> " + extra)); };

(async () => {
  const html = await (await fetch(BASE + "/")).text();
  const errors = [];
  const dom = new JSDOM(html, { url: BASE + "/", runScripts: "dangerously", pretendToBeVisual: true,
    beforeParse(w) {
      w.fetch = (u, o) => fetch(new URL(u, BASE).href, o);
      w.HTMLDialogElement.prototype.showModal = function () { this.setAttribute("open", ""); };
      w.HTMLDialogElement.prototype.close = function () { this.removeAttribute("open"); };
      w.confirm = () => true;
      w.addEventListener("error", e => errors.push(String(e.error || e.message)));
      w.console.error = (...a) => errors.push(a.join(" "));
    } });
  const w = dom.window, d = w.document, $ = s => d.querySelector(s), $$ = s => [...d.querySelectorAll(s)];
  const txt = s => ($(s)?.textContent || "").replace(/\u00a0/g, " ").replace(/\s+/g, " ").trim();
  // jsdom не даёт обращаться к полям формы по имени (form.qty), как это делают браузеры: добавляем
  $$("form").forEach(fm => [...fm.elements].forEach(el => { if (el.name && !(el.name in fm)) Object.defineProperty(fm, el.name, { get: () => fm.elements[el.name] }); }));
  await sleep(1500);

  check("KPI: прибыль 1 610 ₽", txt(".kpi.profit .v") === "1 610 ₽", txt(".kpi.profit .v"));
  check("KPI: маржа 23,3 %", txt(".kpi.profit .s").includes("23,3"), txt(".kpi.profit .s"));
  const kv = $$(".kpi .v").map(e => e.textContent.replace(/\u00a0/g, " "));
  check("KPI: выручка 6 900, себестоимость 4 000, расходы 1 290, остатки 2 800", ["6 900 ₽", "4 000 ₽", "1 290 ₽", "2 800 ₽"].every(x => kv.includes(x)), kv.join("|"));
  check("Товары: 2 строки и итог", $$("#tab-products tbody tr").length === 2 && txt("#tab-products tfoot").includes("1 610"), txt("#tab-products tfoot"));
  check("Площадки: Ozon первая (выручка больше)", $("#tab-marketplaces tbody tr td").textContent === "Ozon");
  check("Остатки: 2 800 ₽ и партии", txt("#tab-stock").includes("Оценка по FIFO") && $$("#tab-stock tbody tr").length >= 5);
  check("Вкладка «Продажи»: 3 продажи", $$("#tab-sales tbody tr").length === 3, String($$("#tab-sales tbody tr").length));
  check("Нет ошибок JS при загрузке (Chart.js с CDN в песочнице не грузится)", errors.filter(e => !/Chart/.test(e)).length === 0, errors.join(" | "));

  // детализация прибыли
  $(".kpi.profit").click(); await sleep(600);
  check("Детализация прибыли: открыта, итог 1 610 ₽", $("#dlg").hasAttribute("open") && txt("#dlgBody tfoot").includes("1 610"), txt("#dlgBody tfoot"));
  $("#dlgClose").click();
  // клик по числу в таблице товаров (себестоимость А = 2 800)
  $$("#tab-products .cell")[1].click(); await sleep(600);
  check("Детализация ячейки таблицы: Себестоимость, товар А, итог 2 800 ₽", txt("#dlgTitle").includes("Себестоимость") && txt("#dlgBody tfoot").includes("2 800"), txt("#dlgTitle") + " / " + txt("#dlgBody tfoot"));
  $("#dlgClose").click();

  // период
  const setDate = async (id, v) => { $("#" + id).value = v; $("#" + id).dispatchEvent(new w.Event("change")); await sleep(700); };
  await setDate("from", "2026-12-06"); await setDate("to", "2026-12-06");
  check("Период 06.12: прибыль 200 ₽, выручка 1 500 ₽", txt(".kpi.profit .v") === "200 ₽" && $$(".kpi .v")[1].textContent.replace(/\u00a0/g, " ").includes("1 500"), txt(".kpi.profit .v"));
  check("Период: остатки не изменились (2 800 ₽)", $$(".kpi .v")[4].textContent.replace(/\u00a0/g, " ") === "2 800 ₽");
  await setDate("from", "2027-01-01"); await setDate("to", "");
  check("Период без данных: прибыль 0 ₽, подсказка в блоке структуры", txt(".kpi.profit .v") === "0 ₽" && txt("#legend").includes("Нет продаж"), txt("#legend"));
  $("#clear").click(); await sleep(700);
  check("«Весь период» возвращает 1 610 ₽", txt(".kpi.profit .v") === "1 610 ₽");

  // добавление продажи через форму: Товар Б, 1 шт по 1 200 ₽, комиссия 100 ₽
  const f = $("#formSale");
  f.date.value = "2026-12-10"; f.marketplace_code.value = "wb"; f.product_sku.value = "B"; f.qty.value = "1"; f.price.value = "1200"; f.commission.value = "100";
  f.dispatchEvent(new w.Event("submit", { cancelable: true })); await sleep(1000);
  check("Форма продажи: прибыль 1 610 + (1200-600-100) = 2 110 ₽", txt(".kpi.profit .v") === "2 110 ₽", txt(".kpi.profit .v") + " / toast: " + txt("#toast"));
  check("Продажи: теперь 4 строки", $$("#tab-sales tbody tr").length === 4, "строк: " + $$("#tab-sales tbody tr").length + " | toast: " + txt("#toast") + " | " + txt("#tab-sales").slice(0,300));
  // продажа сверх остатка: ошибка видна пользователю, данные не меняются
  f.date.value = "2026-12-11"; f.qty.value = "99"; f.price.value = "1"; f.dispatchEvent(new w.Event("submit", { cancelable: true })); await sleep(800);
  check("Продажа сверх остатка: показана ошибка, прибыль прежняя", $("#toast").className === "err" && txt("#toast").includes("Недостаточно") && txt(".kpi.profit .v") === "2 110 ₽", txt("#toast"));
  // поступление задним числом
  const r = $("#formReceipt");
  r.date.value = "2026-11-20"; r.product_sku.value = "A"; r.qty.value = "4"; r.price.value = "500";
  r.dispatchEvent(new w.Event("submit", { cancelable: true })); await sleep(1000);
  check("Поступление задним числом пересчитало прибыль (А стал дешевле)", txt(".kpi.profit .v") !== "2 110 ₽", txt(".kpi.profit .v"));
  // сброс
  $("#reset").click(); await sleep(1000);
  check("Сброс возвращает 1 610 ₽ и 3 продажи", txt(".kpi.profit .v") === "1 610 ₽" && $$("#tab-sales tbody tr").length === 3);

  console.log(`\nИтого: ${results.filter(Boolean).length}/${results.length} проверок прошло`);
  process.exit(results.every(Boolean) ? 0 : 1);
})().catch(e => { console.error("СБОЙ СКРИПТА", e); process.exit(2); });
