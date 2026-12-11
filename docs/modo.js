/* Modo ALUNOS / EQUIPE
   - Alunos (padrão): troca os nomes técnicos pelos nomes "Key" e esconde a parte de opções/GEX.
   - Equipe: vê tudo como antes.
   Trocar neste navegador: abra o link com ?modo=equipe ou ?modo=alunos (fica salvo).
   Para voltar todos ao modo equipe depois: mude PADRAO para "equipe". Os cálculos não mudam. */
(function () {
  const PADRAO = "alunos";
  const NOMES = {
    pt: {cw: "Key Verde", gf: "Key Flip", pw: "Key Vermelha", painel: "Painel Key", panel: "Painel Key"},
    es: {cw: "Key Verde", gf: "Key Flip", pw: "Key Roja", painel: "Panel Key", panel: "Panel Key"},
  };

  const q = new URLSearchParams(location.search).get("modo");
  if (q === "equipe" || q === "alunos") localStorage.modo = q;
  const ALUNO = (localStorage.modo || PADRAO) === "alunos";
  window.MODO_ALUNO = ALUNO;
  if (!ALUNO) return;

  const lang = (localStorage.lang || ((navigator.language || "pt").toLowerCase().startsWith("es") ? "es" : "pt")) === "es" ? "es" : "pt";
  const N = NOMES[lang];

  // frases que falam de opções -> versão neutra (ordem importa)
  const REGRAS = [
    [/Preço onde se concentram as opções de compra \(calls\)\. Muitas vezes o preço tem dificuldade de passar daqui para cima\./g, "Zona onde, muitas vezes, o preço tem dificuldade de passar para cima."],
    [/Preço onde se concentram as opções de venda \(puts\)\. Muitas vezes o preço tem dificuldade de passar daqui para baixo\./g, "Zona onde, muitas vezes, o preço tem dificuldade de passar para baixo."],
    [/Precio donde se concentran las opciones de compra \(calls\)\. Muchas veces al precio le cuesta pasar de aquí hacia arriba\./g, "Zona donde, muchas veces, al precio le cuesta pasar hacia arriba."],
    [/Precio donde se concentran las opciones de venta \(puts\)\. Muchas veces al precio le cuesta pasar de aquí hacia abajo\./g, "Zona donde, muchas veces, al precio le cuesta pasar hacia abajo."],
    [/os grandes participantes do mercado de opções costumam/g, "o mercado costuma"],
    [/los grandes participantes del mercado de opciones suelen/g, "el mercado suele"],
    [/ Isso acontece quando há muitas opções de venda num preço acima do atual\./g, ""],
    [/ Esto pasa cuando hay muchas opciones de venta en un precio por encima del actual\./g, ""],
    [/Checklist GEX \+ CRT/g, "Checklist CRT"],
    [/GEX e Zona Key/g, "Zonas Key"],
    [/GEX y Zona Key/g, "Zonas Key"],
    [/Painel GEX/g, N.painel],
    [/Panel GEX/g, N.panel],
    [/Call Wall/g, N.cw],
    [/Put Wall/g, N.pw],
    [/Gamma Flip/g, N.gf],
    [/\bGEX\b/g, "Key"],
  ];
  const trocar = s => { let t = s; for (const [re, nv] of REGRAS) t = t.replace(re, nv); return t; };

  // esconde blocos técnicos (detalhes de opções, nota de cálculo)
  const css = document.createElement("style");
  css.textContent = "details.adv, p.note, .eq-only { display: none !important; }";
  document.head.appendChild(css);

  const mascarar = root => {
    const w = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
    let n;
    while ((n = w.nextNode())) {
      const v = n.nodeValue;
      if (v && /Wall|Flip|GEX|opç|opcion/.test(v)) { const t = trocar(v); if (t !== v) n.nodeValue = t; }
    }
    root.querySelectorAll && root.querySelectorAll("[title]").forEach(el => { const t = trocar(el.title); if (t !== el.title) el.title = t; });
  };
  const tudo = () => { mascarar(document.body); const t = trocar(document.title); if (t !== document.title) document.title = t; };
  tudo();
  new MutationObserver(ms => {
    for (const m of ms) {
      if (m.type === "characterData") { const v = m.target.nodeValue, t = trocar(v); if (t !== v) m.target.nodeValue = t; }
      else m.addedNodes.forEach(nd => nd.nodeType === 3 ? (trocar(nd.nodeValue) !== nd.nodeValue && (nd.nodeValue = trocar(nd.nodeValue))) : nd.nodeType === 1 && mascarar(nd));
    }
  }).observe(document.body, {childList: true, subtree: true, characterData: true});
})();
