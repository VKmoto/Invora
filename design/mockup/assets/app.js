/* Общий скрипт макетов: то, что нельзя сделать на CSS.
   Всё остальное — нативный <details> и якорные ссылки, поэтому страницы
   читаются и работают даже с отключённым JS. */

(() => {
  "use strict";

  // Шапка: граница появляется только после прокрутки — на первом экране
  // линия под шапкой лишняя.
  const header = document.getElementById("header");
  if (header) {
    const onScroll = () => header.classList.toggle("is-stuck", window.scrollY > 8);
    onScroll();
    window.addEventListener("scroll", onScroll, { passive: true });
  }

  // Мобильное меню
  const toggle = document.getElementById("navToggle");
  if (toggle && header) {
    toggle.addEventListener("click", () => {
      const open = header.classList.toggle("is-open");
      toggle.setAttribute("aria-expanded", String(open));
    });
  }

  // Вкладки в блоках кода: переключение без ухода со страницы
  document.querySelectorAll("[data-tabs]").forEach((group) => {
    const tabs = group.querySelectorAll(".code-tab");
    const panes = group.querySelectorAll("[data-pane]");
    const select = (name) => {
      tabs.forEach((tab) =>
        tab.classList.toggle("is-on", tab.dataset.tab === name)
      );
      panes.forEach((pane) => {
        pane.hidden = pane.dataset.pane !== name;
      });
    };
    tabs.forEach((tab) =>
      tab.addEventListener("click", () => select(tab.dataset.tab))
    );
  });

  // Копирование кода: кнопка показывает результат словами, а не цветом
  document.querySelectorAll("[data-copy]").forEach((button) => {
    button.addEventListener("click", async () => {
      const target = document.querySelector(button.dataset.copy);
      if (!target) return;
      const text = target.innerText.trimEnd();
      try {
        await navigator.clipboard.writeText(text);
        button.textContent = "скопировано";
        button.classList.add("is-done");
      } catch {
        // Буфер обмена может быть запрещён политикой браузера — тогда
        // выделяем текст, чтобы человек скопировал сам.
        const range = document.createRange();
        range.selectNodeContents(target);
        const selection = window.getSelection();
        selection.removeAllRanges();
        selection.addRange(range);
        button.textContent = "выделено";
      }
      setTimeout(() => {
        button.textContent = "копировать";
        button.classList.remove("is-done");
      }, 2000);
    });
  });

  // Подсветка текущего раздела в оглавлении: без библиотек, по позиции
  const links = [...document.querySelectorAll("[data-spy] a[href^='#']")];
  if (links.length) {
    const sections = links
      .map((link) => document.querySelector(link.getAttribute("href")))
      .filter(Boolean);
    const show = () => {
      const line = window.scrollY + 140;
      let current = sections[0];
      for (const section of sections) {
        if (section.offsetTop <= line) current = section;
      }
      links.forEach((link) =>
        link.classList.toggle(
          "is-active",
          current && link.getAttribute("href") === "#" + current.id
        )
      );
    };
    show();
    window.addEventListener("scroll", show, { passive: true });
  }
})();
