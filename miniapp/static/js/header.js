// A wide uploaded logo is a complete wordmark; retain the name for assistive technology.
export function initHeader() {
  const header = document.querySelector(".app-header");
  const logo = header?.querySelector(".logo");
  if (!logo) return;
  const settle = () => {
    if (!logo.getAttribute("src") || !logo.complete) return;
    const loaded = logo.naturalWidth > 0 && logo.naturalHeight > 0;
    logo.hidden = !loaded;
    header.classList.toggle("has-wordmark", loaded && logo.naturalWidth / logo.naturalHeight >= 2.2);
  };
  logo.addEventListener("load", settle);
  logo.addEventListener("error", settle);
  const syncTheme = () => {
    const src = document.documentElement.dataset.theme === "dark"
      ? (logo.dataset.darkSrc || logo.dataset.lightSrc) : logo.dataset.lightSrc;
    if (!src) {
      logo.hidden = true;
      header.classList.remove("has-wordmark");
      logo.removeAttribute("src");
      return;
    }
    if (logo.getAttribute("src") !== src) {
      logo.hidden = true;
      header.classList.remove("has-wordmark");
      logo.setAttribute("src", src);
    }
    settle();
  };
  new MutationObserver(syncTheme).observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
  syncTheme();
}
