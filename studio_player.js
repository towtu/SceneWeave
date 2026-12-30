// Keep video bytes in Streamlit's media server. Only the five frame buttons need JS.
(() => {
  let attempts = 0;
  function connect() {
    const strip = document.querySelector('.st-key-screen .filmstrip');
    const video = document.querySelector('.st-key-screen video');
    if (!strip || !video) {
      if (++attempts < 75) requestAnimationFrame(connect);
      return;
    }
    if (video.sceneweaveStrip === strip) return;
    video.sceneweaveStrip = strip;
    video.sceneweaveListeners?.abort();
    const controller = new AbortController();
    video.sceneweaveListeners = controller;
    const options = {signal: controller.signal};
    const buttons = Array.from(strip.querySelectorAll('button'));
    const markers = buttons.map(b => Number(b.dataset.at));
    const cover = document.createElement("button");
    const setMark = () => {
      if (cover.isConnected) return;
      const step = markers.findIndex((at, i) =>
        i === markers.length - 1 || video.currentTime < (at + markers[i + 1]) / 2);
      buttons.forEach((b, i) => b.setAttribute('aria-current', String(i === step)));
    };
    cover.type = "button";
    cover.className = "poster-action";
    cover.setAttribute("aria-label", "Play video");
    video.parentElement.querySelector(".poster-action")?.remove();
    video.tabIndex = 0;
    function reveal() {
      cover.remove();
      video.tabIndex = 0;
      setMark();
    }
    if (video.currentTime < 0.1 && video.paused) {
      video.tabIndex = -1;
      cover.style.backgroundImage = 'url("' + strip.dataset.poster + '")';
      cover.addEventListener("click", () => {
        video.play().then(() => video.focus()).catch(reveal);
      }, options);
      video.parentElement.append(cover);
    }
    buttons.forEach((button, index) => {
      button.addEventListener('click', () => {
        reveal();
        video.currentTime = markers[index];
        setMark();
      }, options);
    });
    video.addEventListener('play', reveal, options);
    video.addEventListener('timeupdate', setMark, options);
    strip.hidden = false;
    setMark();
  }
  connect();
})();
