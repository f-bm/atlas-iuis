#!/usr/bin/env python3
"""
Atlas IUIS 2024 — Générateur quotidien automatisé (GitHub Actions)
- Lit la prochaine IEI en attente dans scripts/queue.json
- Génère une illustration médicale de physiopathologie via Gemini Image API (fiches/images/)
- Génère la fiche complète en 11 blocs (illustration médicale en Section 4 + algorithme Mermaid en Section 8)
- Indexe automatiquement dans la base Notion "Maladies IUIS 2024" avec bloc image natif
- Génère automatiquement le quiz hebdomadaire (10 questions) tous les 7 jours
"""

import base64
import json
import os
import re
import subprocess
import urllib.error
import urllib.request
from datetime import datetime, timezone

GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
NOTION_TOKEN = os.environ.get("NOTION_TOKEN", "").strip()
DRY_RUN = os.environ.get("DRY_RUN", "false").lower() == "true"
REPO_SLUG = os.environ.get("GITHUB_REPOSITORY", "f-bm/atlas-iuis")

QUEUE_PATH = os.path.join(os.path.dirname(__file__), "queue.json")
FICHES_DIR = os.path.join(os.path.dirname(__file__), "..", "fiches")
IMAGES_DIR = os.path.join(FICHES_DIR, "images")


def http_json(method, url, headers, payload=None, timeout=120):
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"HTTP {e.code} on {url}: {body}")


def call_gemini_text(prompt):
    if not GEMINI_API_KEY:
        raise RuntimeError("GEMINI_API_KEY manquante.")
    models = [
        "neon",
        "carbon",
        "gemini-pro-latest",
        "gemini-flash-latest",
        "gemini-3.8-flash",
        "gemini-3.1-flash-lite",
    ]
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "tools": [{"google_search": {}}],
        "generationConfig": {"temperature": 0.2},
    }
    last_err = None
    for model in models:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={GEMINI_API_KEY}"
        try:
            res = http_json("POST", url, {"Content-Type": "application/json"}, payload, timeout=180)
            parts = res["candidates"][0]["content"]["parts"]
            print(f"Modèle texte utilisé : {model}")
            return "".join(p.get("text", "") for p in parts).strip()
        except Exception as e:
            print(f"Échec texte sur {model} : {e}")
            last_err = e
    raise last_err


def generate_medical_illustration(item, out_path):
    """Génère une illustration médicale scientifique (PNG) de la physiopathologie via Gemini Image API."""
    if not GEMINI_API_KEY:
        return False
    prompt = (
        f"Create a clean, publication-grade scientific medical illustration in the style of Nature Reviews Immunology "
        f"or New England Journal of Medicine (NEJM), on a crisp white background, explaining the molecular and cellular "
        f"pathophysiology of {item['name']} (gene: {item['gene']}, IUIS 2024 Table {item['table']}). "
        f"Show the relevant immune cell(s), membrane receptors, intracellular signaling cascade, protein defect caused by "
        f"the {item['gene']} mutation (highlighted with a clear red stop/blockage marker), and downstream immunological "
        f"consequences. Use clean vector-like anatomical/cellular art, harmonious blue/teal/coral clinical palette, "
        f"and concise, highly legible labels in French. Wide 16:9 layout, no watermarks, no cluttered text paragraphs."
    )
    image_models = [
        "gemini-3.1-flash-image",
        "gemini-3.1-flash-image-preview",
        "gemini-2.5-flash-image",
    ]
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"responseModalities": ["IMAGE"]},
    }
    for model in image_models:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={GEMINI_API_KEY}"
        try:
            res = http_json("POST", url, {"Content-Type": "application/json"}, payload, timeout=180)
            for cand in res.get("candidates", []):
                for part in cand.get("content", {}).get("parts", []):
                    inline = part.get("inlineData") or part.get("inline_data")
                    if inline and inline.get("data"):
                        os.makedirs(os.path.dirname(out_path), exist_ok=True)
                        with open(out_path, "wb") as f:
                            f.write(base64.b64decode(inline["data"]))
                        print(f"Illustration médicale générée via {model} : {out_path}")
                        return True
        except Exception as e:
            print(f"Échec image sur {model} : {e}")
    return False


def publish_image_to_git(rel_image_path, item):
    """Pousse l'image sur GitHub avant l'indexation Notion afin que son URL publique soit immédiatement valide."""
    try:
        subprocess.run(["git", "config", "user.name", "atlas-iuis-bot"], check=True)
        subprocess.run(["git", "config", "user.email", "atlas-iuis-bot@users.noreply.github.com"], check=True)
        subprocess.run(["git", "add", rel_image_path], check=True)
        diff = subprocess.run(["git", "diff", "--cached", "--quiet"])
        if diff.returncode != 0:
            subprocess.run(["git", "commit", "-m", f"Atlas IUIS: Illustration médicale #{item['num']} ({item['gene']})"], check=True)
            subprocess.run(["git", "push"], check=True)
        return f"https://raw.githubusercontent.com/{REPO_SLUG}/main/{rel_image_path}"
    except Exception as e:
        print(f"Avertissement push image : {e}")
        return f"https://raw.githubusercontent.com/{REPO_SLUG}/main/{rel_image_path}"


# ==================== NOTION HELPERS ====================

def notion_headers():
    return {
        "Authorization": f"Bearer {NOTION_TOKEN}",
        "Notion-Version": "2022-06-28",
        "Content-Type": "application/json",
    }


def notion_req(method, path, payload=None):
    return http_json(method, f"https://api.notion.com/v1{path}", notion_headers(), payload, timeout=60)


def parse_rich_text(text):
    if not text:
        return []
    pattern = re.compile(
        r'(\*\*\*[^*]+?\*\*\*|\*\*[^*]+?\*\*|\*[^*\n]+?\*|`[^`\n]+?`|\[[^\]]+?\]\(https?://[^)]+?\))'
    )
    parts = []
    pos = 0
    for m in pattern.finditer(text):
        if m.start() > pos:
            parts.append((text[pos:m.start()], {}, None))
        tok = m.group(0)
        if tok.startswith("***") and tok.endswith("***"):
            parts.append((tok[3:-3], {"bold": True, "italic": True}, None))
        elif tok.startswith("**") and tok.endswith("**"):
            parts.append((tok[2:-2], {"bold": True}, None))
        elif tok.startswith("*") and tok.endswith("*"):
            parts.append((tok[1:-1], {"italic": True}, None))
        elif tok.startswith("`") and tok.endswith("`"):
            parts.append((tok[1:-1], {"code": True}, None))
        elif tok.startswith("["):
            lm = re.match(r'\[([^\]]+?)\]\((https?://[^)]+?)\)', tok)
            if lm:
                parts.append((lm.group(1), {}, lm.group(2)))
            else:
                parts.append((tok, {}, None))
        pos = m.end()
    if pos < len(text):
        parts.append((text[pos:], {}, None))

    rich = []
    for content, ann, link in parts:
        for i in range(0, len(content), 1900):
            chunk = content[i:i + 1900]
            if not chunk:
                continue
            obj = {"type": "text", "text": {"content": chunk}}
            if link:
                obj["text"]["link"] = {"url": link}
            if ann:
                obj["annotations"] = ann
            rich.append(obj)
    return rich


def md_to_notion_blocks(md_text):
    lines = md_text.splitlines()
    blocks = []
    i, n = 0, len(lines)
    while i < n:
        line = lines[i]
        stripped = line.strip()
        if not stripped:
            i += 1
            continue
        if stripped == "---":
            blocks.append({"object": "block", "type": "divider", "divider": {}})
            i += 1
            continue

        # Image Markdown -> bloc image natif Notion
        img_m = re.match(r'^!\[([^\]]*)\]\((https?://[^)]+)\)$', stripped)
        if img_m:
            caption, img_url = img_m.group(1).strip(), img_m.group(2).strip()
            img_block = {
                "object": "block",
                "type": "image",
                "image": {"type": "external", "external": {"url": img_url}},
            }
            if caption:
                img_block["image"]["caption"] = parse_rich_text(caption)
            blocks.append(img_block)
            i += 1
            continue

        if stripped.startswith("```"):
            lang = stripped[3:].strip().lower() or "plain text"
            code_lines = []
            i += 1
            while i < n and not lines[i].strip().startswith("```"):
                code_lines.append(lines[i])
                i += 1
            i += 1
            code_str = "\n".join(code_lines)
            notion_lang = "mermaid" if lang == "mermaid" else "plain text"
            rich_code = [{"type": "text", "text": {"content": code_str[k:k + 1900]}} for k in range(0, len(code_str), 1900)]
            blocks.append({
                "object": "block",
                "type": "code",
                "code": {"rich_text": rich_code or [{"type": "text", "text": {"content": ""}}], "language": notion_lang},
            })
            continue
        if stripped.startswith(">"):
            q_lines = []
            while i < n and lines[i].strip().startswith(">"):
                q_lines.append(lines[i].strip()[1:].strip())
                i += 1
            icon, color = "💡", "blue_background"
            if q_lines and q_lines[0].startswith("[!"):
                tag = q_lines[0].upper()
                q_lines = q_lines[1:]
                if "IMPORTANT" in tag:
                    icon, color = "📘", "purple_background"
                elif "TIP" in tag:
                    icon, color = "⚡", "blue_background"
                elif "WARNING" in tag or "CAUTION" in tag:
                    icon, color = "⚠️", "yellow_background"
            blocks.append({
                "object": "block",
                "type": "callout",
                "callout": {
                    "rich_text": parse_rich_text(" ".join(l for l in q_lines if l)),
                    "icon": {"type": "emoji", "emoji": icon},
                    "color": color,
                },
            })
            continue
        if stripped.startswith("|") and "|" in stripped[1:]:
            tbl_lines = []
            while i < n and lines[i].strip().startswith("|"):
                tbl_lines.append(lines[i].strip())
                i += 1
            rows = []
            for tl in tbl_lines:
                cells = [c.strip() for c in tl.strip("|").split("|")]
                if all(re.match(r'^:?-+:?$', c) for c in cells if c != ""):
                    continue
                rows.append(cells)
            if rows:
                width = max(len(r) for r in rows)
                t_rows = []
                for r in rows:
                    padded = r + [""] * (width - len(r))
                    t_rows.append({
                        "object": "block",
                        "type": "table_row",
                        "table_row": {"cells": [parse_rich_text(c) for c in padded]},
                    })
                blocks.append({
                    "object": "block",
                    "type": "table",
                    "table": {"table_width": width, "has_column_header": True, "has_row_header": False, "children": t_rows},
                })
            continue
        if stripped.startswith("### "):
            blocks.append({"object": "block", "type": "heading_3", "heading_3": {"rich_text": parse_rich_text(stripped[4:].strip())}})
            i += 1
            continue
        if stripped.startswith("## "):
            blocks.append({"object": "block", "type": "heading_2", "heading_2": {"rich_text": parse_rich_text(stripped[3:].strip())}})
            i += 1
            continue
        if stripped.startswith("# "):
            blocks.append({"object": "block", "type": "heading_1", "heading_1": {"rich_text": parse_rich_text(stripped[2:].strip())}})
            i += 1
            continue
        if re.match(r'^[-*] ', stripped):
            blocks.append({"object": "block", "type": "bulleted_list_item", "bulleted_list_item": {"rich_text": parse_rich_text(stripped[2:].strip())}})
            i += 1
            continue
        nm = re.match(r'^\d+\.\s+(.*)$', stripped)
        if nm:
            blocks.append({"object": "block", "type": "numbered_list_item", "numbered_list_item": {"rich_text": parse_rich_text(nm.group(1).strip())}})
            i += 1
            continue
        blocks.append({"object": "block", "type": "paragraph", "paragraph": {"rich_text": parse_rich_text(stripped)}})
        i += 1
    return blocks


def find_notion_disease_page(db_id, search_term):
    res = notion_req("POST", f"/databases/{db_id}/query", {
        "filter": {"or": [
            {"property": "Gene", "rich_text": {"contains": search_term}},
            {"property": "Disease", "title": {"contains": search_term}},
        ]},
        "page_size": 5,
    })
    results = res.get("results", [])
    return results[0] if results else None


def append_blocks_to_notion(page_id, blocks):
    for idx in range(0, len(blocks), 90):
        notion_req("PATCH", f"/blocks/{page_id}/children", {"children": blocks[idx:idx + 90]})


# ==================== MAIN PIPELINE ====================

def build_fiche_prompt(item, image_url=None):
    schema1_instruction = (
        f"NE METS PAS de diagramme Mermaid dans la Section 4 : insère exactement cette ligne d'illustration médicale sur sa propre ligne, suivie d'une légende sourcée (`[N]`) :\n"
        f"![Illustration médicale — Physiopathologie de {item['name']} ({item['gene']})]({image_url})"
        if image_url
        else "Décris clairement la cascade moléculaire et le site de blocage cellulaire (sans diagramme Mermaid), intégralement sourcée (`[N]`)."
    )
    return f"""Tu es un immunologiste clinicien expert rédigeant la Fiche #{item['num']} ({item['day']}, Semaine {item['week']}) du protocole **Atlas IUIS 2024**.

Cible : **{item['name']}** (Gène : *{item['gene']}*, Table IUIS 2024 : **{item['table']}**).

Utilise Google Search pour vérifier les données des registres (ESID, USIDNET, IPINet, CEREDIH, PIDTC), la classification IUIS 2024 (Poli MC et al., *J Hum Immun* 2025 ; PMID: 41608114 / PMCID: PMC12829761), les recommandations récentes (ESID, AAAAI/ACAAI, PNDS) et 4 à 5 publications majeures récentes (2022–2026).

### RÈGLES STRICTES DE TRAÇABILITÉ BIBLIOGRAPHIQUE (FORMAT VANCOUVER NUMÉROTÉ)
1. **Couverture intégrale (Blocs 0 à 9 + tableaux et légendes)** : **chaque information factuelle** mentionnée dans la fiche — chiffre épidémiologique ou de registre, jalon historique, mécanisme moléculaire, variant génétique, fréquence clinique, critère diagnostique, biomarqueur, posologie, recommandation de prise en charge, résultat d'essai clinique ou nouveauté — **DOIT** comporter un renvoi bibliographique inline au format **Vancouver numéroté** (`[1]`, `[2, 3]`, `[4–6]`), **y compris dans les tableaux Markdown et les légendes des schémas/illustrations**.
2. **Identifiants vérifiés & zéro invention** : **n'invente JAMAIS** une référence, un auteur, un titre ou un identifiant (`PMID`, `PMCID`, `DOI`, `NCT`, URL). Chaque source citée doit avoir été vérifiée via Google Search et comporter ses identifiants exacts vérifiés (`PMID` / `PMCID` / `DOI` / `NCT` / URL officielle de guideline ou base de référence OMIM/IUIS/ClinVar/LOVD).
3. **Correspondance bijective stricte (1 pour 1) & zéro référence orpheline** :
   - Numérotation continue (`[1]` à `[K]`) dans l'ordre exact de première apparition dans le texte.
   - Tout renvoi `[N]` présent dans les Blocs 0 à 9 doit correspondre exactement à l'entrée `N.` de la section `## 10. Bibliographie complète`.
   - Toute entrée de la section `## 10. Bibliographie complète` doit être citée au moins une fois dans les Blocs 0 à 9 (**zéro référence orpheline**).
4. **Audit final obligatoire avant de répondre** : relis l'ensemble de la fiche pour vérifier qu'aucun paragraphe factuel, chiffre, tableau ou légende ne manque de citation `[N]` et que la bijection texte ↔ bibliographie est 100 % exacte.

Rédige en **français médical rigoureux** (gènes HGNC en italique) la fiche complète au format Markdown avec **exactement les 11 blocs** :
- `# Fiche #{item['num']} — {item['name']}`
- Callout `> [!IMPORTANT]` avec Semaine {item['week']}, {item['day']} et Table IUIS {item['table']}
- `## 0. Carte d'identité IUIS 2024` (tableau Markdown sourcé `[1]` : Table, Sous-table, Gène(s), Locus, Transmission, OMIM, Rang de priorité)
- `## 1. TL;DR (Synthèse exécutive)` (callout `> [!TIP]` de 6–8 lignes, sourcé `[N]`)
- `## 2. Contexte historique` (chaque jalon sourcé `[N]`)
- `## 3. Épidémiologie & Données de registres` (chaque chiffre rattaché à sa source `[N]`)
- `## 4. Physiopathologie, Génétique moléculaire & Illustration médicale` ({schema1_instruction})
- `## 5. Présentation clinique, Pathogènes & Phénotype immunologique` (chaque fréquence et biomarqueur sourcé `[N]`)
- `## 6. Complications à long terme & Défis non résolus` (chaque prévalence/risque sourcé `[N]`)
- `## 7. Avenues thérapeutiques` (chaque posologie, objectif biologique, cohorte HSCT et essai clinique sourcé `[N]`)
- `## 8. Section pratique (Bedside, Guidelines & Schéma 2)` (inclure les critères diagnostiques & suivi sourcés `[N]`, un bloc ` ```mermaid ` `flowchart TD` pour l'algorithme diagnostique et de prise en charge, un tableau Markdown de diagnostic différentiel avec citations `[N]`, et 6 à 8 perles cliniques numérotées sourcées `[N]`)
- `## 9. Nouveautés & Littérature récente (2022–2026)` (4 à 5 publications majeures synthétisées avec chiffres clés et renvois `[N]`)
- `## 10. Bibliographie complète` — liste numérotée `1.`, `2.`, ..., `K.` dans l'ordre exact d'apparition au **format Vancouver enrichi** :
  - Articles scientifiques : `N. Auteur1, Auteur2, Auteur3, et al. Titre complet. *Revue*. Année;Vol(Num):Pages. PMID: XXXXXXXX | PMCID: PMCXXXXXXX | DOI: 10.xxxx/...`
  - Essais cliniques : `N. Titre de l'étude. ClinicalTrials.gov Identifier: NCTXXXXXXXX (Phase, statut, année). URL`
  - Guidelines / Registres / Bases : `N. Organisme/Auteurs. Titre du référentiel ou de la base (IUIS, ESID, AAAAI/ACAAI, PNDS, OMIM, ClinVar/LOVD). Année. DOI ou URL officielle.`

Ne mets aucun commentaire avant ou après le Markdown."""


def build_quiz_prompt(week_items, past_items):
    recent_str = ", ".join(f"{x['day']} {x['name']} ({x['gene']})" for x in week_items)
    past_str = ", ".join(f"{x['day']} {x['name']} ({x['gene']})" for x in past_items) if past_items else "XLA (BTK), DICV (CVID)"
    return f"""Tu es un immunologiste clinicien rédigeant le **Quiz hebdomadaire — Semaine {week_items[0]['week']}** du protocole Atlas IUIS 2024.

Génère exactement **10 questions QCM** (vignettes cliniques, pièges diagnostiques, mécanismes moléculaires, conduites à tenir) :
- **5 questions** sur les IEI de cette semaine : {recent_str}
- **5 questions rétrospectives** (répétition espacée) sur : {past_str}

### RÈGLES STRICTES DE CITATIONS VANCOUVER NUMÉROTÉES `[N]`
- Chaque explication de réponse (et chaque chiffre, critère, posologie ou mécanisme clé cité) **DOIT** comporter des renvois bibliographiques inline au format Vancouver numéroté (`[1]`, `[2, 3]`).
- Utilise Google Search pour vérifier tous les identifiants (`PMID` / `PMCID` / `DOI` / `NCT` / URL officielle) ; **n'invente JAMAIS** de référence ni d'identifiant.
- Correspondance bijective stricte 1 pour 1 entre les renvois `[N]` du quiz (numérotés dans l'ordre de première apparition) et la section finale `## Bibliographie complète` (**zéro référence orpheline**).

Format strict pour chaque question :
### Question N — [Sujet]
Énoncé de la vignette clinique...
- A) ...
- B) ...
- C) ...
- D) ...
**Réponse correcte : X** — Explication détaillée en 3–4 lignes avec citations Vancouver `[N]`.

Termine par :
## Bibliographie complète
Liste numérotée `1.` à `K.` au **format Vancouver enrichi** (`Auteurs. Titre. *Revue*. Année;Vol(Num):Pages. PMID: ... | PMCID: ... | DOI: ...`)."""


def main():
    with open(QUEUE_PATH, "r", encoding="utf-8") as f:
        queue = json.load(f)

    pending = [it for it in queue["items"] if it["status"] == "pending"]
    if not pending:
        print("Toutes les fiches de queue.json sont déjà terminées.")
        return

    item = pending[0]
    print(f"Lancement Fiche #{item['num']} ({item['day']}) : {item['name']}")

    slug = re.sub(r'[^a-z0-9]+', '_', item['gene'].lower()).strip('_')
    rel_img_path = f"fiches/images/schema1_{item['num']}_{slug}.png"
    abs_img_path = os.path.join(IMAGES_DIR, f"schema1_{item['num']}_{slug}.png")

    image_url = None
    if generate_medical_illustration(item, abs_img_path):
        image_url = publish_image_to_git(rel_img_path, item)

    fiche_md = call_gemini_text(build_fiche_prompt(item, image_url=image_url))
    os.makedirs(FICHES_DIR, exist_ok=True)
    md_filename = f"fiche_{item['num']}_{slug}.md"
    md_path = os.path.join(FICHES_DIR, md_filename)
    with open(md_path, "w", encoding="utf-8") as f:
        f.write(fiche_md)
    print(f"Markdown sauvegardé : {md_path}")

    notion_url = "(dry-run)"
    if not DRY_RUN:
        if not NOTION_TOKEN:
            raise RuntimeError("NOTION_TOKEN manquant.")
        page = find_notion_disease_page(queue["notion_database_id"], item["notion_search"])
        if page:
            page_id = page["id"]
            notion_url = page.get("url", "")
            notion_req("PATCH", f"/pages/{page_id}", {
                "properties": {"Statut": {"select": {"name": "📝 Notes disponibles"}}}
            })
            blocks = [{"object": "block", "type": "divider", "divider": {}}] + md_to_notion_blocks(fiche_md)
            append_blocks_to_notion(page_id, blocks)
            print(f"Indexé dans Notion : {notion_url}")
        else:
            print(f"ATTENTION: Page Notion non trouvée pour '{item['notion_search']}'.")

    item["status"] = "done"
    item["completed_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    week_items = [x for x in queue["items"] if x["week"] == item["week"]]
    if all(x["status"] == "done" for x in week_items):
        past_items = [x for x in queue["items"] if x["week"] < item["week"] and x["status"] == "done"]
        quiz_md = call_gemini_text(build_quiz_prompt(week_items, past_items))
        quiz_path = os.path.join(FICHES_DIR, f"quiz_semaine_{item['week']}.md")
        with open(quiz_path, "w", encoding="utf-8") as f:
            f.write(quiz_md)
        if not DRY_RUN and queue.get("notion_quiz_page_id"):
            q_blocks = [{"object": "block", "type": "divider", "divider": {}}] + md_to_notion_blocks(quiz_md)
            append_blocks_to_notion(queue["notion_quiz_page_id"], q_blocks)
            print(f"Quiz Semaine {item['week']} ajouté dans Notion.")

    with open(QUEUE_PATH, "w", encoding="utf-8") as f:
        json.dump(queue, f, indent=2, ensure_ascii=False)

    notif_path = os.path.join(FICHES_DIR, "latest_notification.txt")
    with open(notif_path, "w", encoding="utf-8") as f:
        f.write(
            f"Nouvelle fiche Atlas IUIS 2024 disponible !\n\n"
            f"Fiche #{item['num']} ({item['day']}, Semaine {item['week']}) : {item['name']} ({item['gene']})\n"
            f"Table IUIS : {item['table']}\n"
            f"Lien Notion : {notion_url}\n"
        )
    print("Terminé avec succès.")


if __name__ == "__main__":
    main()
