// Двойное нажатие «Оплатить»: после первого нажатия кнопка блокируется.
// Это удобство для покупателя; защищает от двойного заказа сервер (одинаковый form_key).
document.querySelectorAll("form[data-once]").forEach((form) => {
  form.addEventListener("submit", () => {
    const btn = form.querySelector("button[type=submit]");
    if (btn) { btn.disabled = true; btn.textContent = "Переходим к оплате…"; }
  });
});
