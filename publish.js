(async function () {
  const fields = new URLSearchParams(location.hash.slice(1));
  history.replaceState(null, "", location.pathname);
  const id = fields.get("cid");
  const ticket = fields.get("ticket");
  const manifest = fields.get("manifest");
  const status = document.querySelector("#status");
  const button = document.querySelector("button");

  if (!/^[A-F0-9]{16}$/.test(id || "") || !/^[0-9a-f]{64}$/.test(ticket || "") || (manifest || "").length !== 1336) {
    status.textContent = "Open this page from Games \u2192 Settings \u2192 360sona \u2192 Publish avatar.";
    return;
  }

  try {
    const script = document.createElement("script");
    await new Promise((resolve, reject) => {
      script.onload = resolve;
      script.onerror = reject;
      script.src = "https://360sona.com/sona-runtime.js";
      document.head.appendChild(script);
    });
    const rt = new SonaRuntime(document.querySelector("#avatar"));
    await rt.ready;
    const shown = new Promise((resolve, reject) => {
      rt.on("shown", resolve);
      rt.on("error", reject);
      setTimeout(() => reject(Error("timeout")), 45000);
    });
    await Promise.all([rt.avatar(manifest), shown]);
    await rt.shot("full");
    await rt.play("still");
    button.disabled = false;
    status.textContent = "Ready to publish. This permission expires in five minutes.";
    button.onclick = async () => {
      button.disabled = true;
      try {
        const data = await rt.snapshot();
        if (!data.startsWith("data:image/png;base64,")) throw Error("PNG");
        const bytes = Uint8Array.from(atob(data.split(",")[1]), c => c.charCodeAt(0));
        const response = await fetch("/avatar/" + id, {
          method: "PUT",
          redirect: "error",
          headers: {
            "Content-Type": "image/png",
            "X-Publish-Ticket": ticket,
            "X-Avatar-Manifest": manifest
          },
          body: bytes
        });
        if (!response.ok) throw Error("Upload");
        status.textContent = "Published! Both PC and WP8.1 Games will show your avatar now.";
      } catch {
        status.textContent = "Couldn\u2019t publish. Start again from Games.";
      }
    };
  } catch {
    status.textContent = "Couldn\u2019t draw the avatar. Open this page in a browser with WebGL enabled.";
  }
})();
