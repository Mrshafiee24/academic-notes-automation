/* DOM-based semantic pagination. No source text is fetched or executed. */
(segmentation => {
    const source = document.querySelector("#source");
    const pages = document.querySelector("#pages");
    const warnings = [];
    const atoms = ".ana-math,img";
    const heading = /^H[1-6]$/;
    const setDirections = root => root.querySelectorAll("p,h1,h2,h3,h4,h5,h6,li,td,th,ul,ol,blockquote,figcaption")
        .forEach(el => el.setAttribute("dir", "auto"));
    setDirections(source);
    // Associate conventional adjacent figure captions without changing their text.
    for (const p of [...source.children]) {
        const next = p.nextElementSibling;
        if (p.tagName === "P" && p.children.length === 1 && p.firstElementChild.tagName === "IMG"
            && !p.textContent.trim() && next?.tagName === "P"
            && /^(figure\b|fig\.|شکل|تصویر)/iu.test(next.textContent.trim())) {
            const figure = document.createElement("figure");
            p.before(figure);
            figure.append(p);
            const caption = document.createElement("figcaption");
            caption.setAttribute("dir", "auto");
            caption.append(...next.childNodes);
            next.remove();
            figure.append(caption);
        }
    }
    const blocks = [...source.children];
    if (!blocks.length) throw Error("LAYOUT_EMPTY");
    // Preserve text exactly, excluding only HTML formatting whitespace between
    // structural row/item wrappers. In particular code and prose spaces survive.
    const signature = el => {
        const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
        const pieces = [];
        let node;
        while ((node = walker.nextNode())) {
            if (!node.data.trim() && node.parentElement.matches("table,thead,tbody,tfoot,tr,ul,ol,blockquote"))
                continue;
            pieces.push(node.data);
        }
        const text = pieces.join("");
        const ids = [...el.querySelectorAll(atoms)].map(n => n.dataset.atom);
        if (el.matches(atoms)) ids.unshift(el.dataset.atom);
        return {text, ids};
    };
    source.querySelectorAll(atoms).forEach((el, i) => { el.dataset.atom = String(i + 1); });
    const originals = blocks.map(signature);
    // Text and math/image IDs alone cannot detect lost emphasis, code
    // wrappers, hard breaks or other non-text structure. Assign temporary
    // identities to semantic nodes (not KaTeX's internal implementation).
    // Verify their ancestry and attributes, allowing only deliberate splits.
    const records = new Map();
    const indivisible = atoms + ",br,hr";
    const identity = "data-ana-structure";
    // Each ordered-list parent is immutable during marking/verification.
    // Cache its child indices instead of rescanning it for every item.
    const listIndices = new WeakMap();
    const listNumber = el => {
        const parent = el.parentElement;
        if (el.tagName !== "LI" || parent?.tagName !== "OL") return null;
        if (!listIndices.has(parent))
            listIndices.set(parent, new Map([...parent.children].map((child, i) => [child, i])));
        return parent.start + listIndices.get(parent).get(el);
    };
    const attributes = el => JSON.stringify([...el.attributes]
        .filter(a => ![identity, "data-block", "data-fragment", "dir"].includes(a.name)
            && !(el.tagName === "OL" && a.name === "start"))
        .map(a => [a.name, a.value]).sort((a, b) => a[0].localeCompare(b[0])));
    const mark = el => {
        const id = String(records.size + 1);
        const number = listNumber(el);
        records.set(id, {tag: el.tagName, attrs: attributes(el),
            dir: el.getAttribute("dir"), resolved: getComputedStyle(el).direction,
            number, empty: false,
            atomic: el.matches(indivisible) ? el.innerHTML : null});
        el.setAttribute(identity, id);
        if (!el.matches(indivisible)) [...el.children].forEach(mark);
    };
    blocks.forEach(mark);
    // Adjacent text runs under the same original ancestor path may be split
    // across pages. All other leaves, including originally empty nodes,
    // must survive exactly once in their original order.
    const mergeRuns = runs => {
        const result = [];
        for (const entry of runs) {
            const last = result[result.length - 1];
            if (entry[1] === "text" && last?.[1] === "text" && entry[0] === last[0])
                last[2] += entry[2];
            else result.push([...entry]);
        }
        return result;
    };
    const structure = (root, original = false) => {
        const runs = [];
        const fail = () => { throw Error("LAYOUT_STRUCTURE:" + (root.dataset.block || "0")); };
        const visit = (node, path) => {
            if (node.nodeType === Node.TEXT_NODE) {
                if (!node.data.trim() && node.parentElement.matches("table,thead,tbody,tfoot,tr,ul,ol,blockquote"))
                    return;
                if (node.data) runs.push([path, "text", node.data]);
                return;
            }
            if (node.nodeType !== Node.ELEMENT_NODE) return;
            const id = node.getAttribute(identity);
            const record = records.get(id);
            const dir = node.getAttribute("dir");
            if (!record || record.tag !== node.tagName || record.attrs !== attributes(node)
                || (dir !== record.dir && !(record.dir === "auto" && dir === record.resolved)))
                fail();
            if (record.number !== null && listNumber(node) !== record.number)
                fail();
            const next = path + "/" + id;
            if (record.atomic !== null) {
                if (node.innerHTML !== record.atomic) fail();
                runs.push([next, "atom"]);
                return;
            }
            const start = runs.length;
            [...node.childNodes].forEach(child => visit(child, next));
            if (original && runs.length === start) record.empty = true;
            if (record.empty && runs.length === start) runs.push([next, "empty"]);
        };
        visit(root, "");
        return mergeRuns(runs);
    };
    const originalStructures = blocks.map(block => structure(block, true));
    // Resolve the original auto direction before detaching the source.
    // A continuation may start with a different script than its original block.
    const directions = new Map(blocks.filter(el => el.getAttribute("dir") === "auto")
        .map(el => [el, getComputedStyle(el).direction]));
    const cloneBlock = el => {
        const clone = el.cloneNode(false);
        if (directions.has(el)) clone.setAttribute("dir", directions.get(el));
        return clone;
    };
    const fragments = blocks.map(() => []);
    source.remove();

    let inner;
    const newPage = () => {
        const sheet = document.createElement("section");
        sheet.className = "sheet";
        sheet.dataset.page = String(pages.children.length + 1);
        inner = document.createElement("div");
        inner.className = "inner";
        sheet.append(inner);
        pages.append(sheet);
        if (pages.children.length > 500) throw Error("LAYOUT_PAGE_LIMIT");
    };
    const tolerance = 0.8;
    const fits = () => {
        const bounds = inner.getBoundingClientRect();
        // flow-root contains the top-level margins. Checking every direct child
        // avoids trusting scrollHeight alone (which rounds to integer pixels).
        return [...inner.children].every(el => {
            const rect = el.getBoundingClientRect();
            return rect.bottom <= bounds.bottom + tolerance
                && rect.top >= bounds.top - tolerance
                && rect.left >= bounds.left - tolerance
                && rect.right <= bounds.right + tolerance;
        }) && inner.scrollHeight <= Math.ceil(bounds.height + tolerance)
           && inner.scrollWidth <= Math.ceil(bounds.width + tolerance);
    };
    const probe = nodes => {
        inner.append(...nodes);
        const ok = fits();
        nodes.forEach(el => el.remove());
        return ok;
    };
    const fitsOnEmptyPage = block => {
        const previousInner = inner;
        newPage();
        const sheet = inner.parentElement;
        const ok = probe([block.cloneNode(true)]);
        sheet.remove();
        inner = previousInner;
        return ok;
    };
    const commit = (el, index) => {
        el.dataset.block = String(index + 1);
        el.dataset.fragment = String(fragments[index].length + 1);
        inner.append(el);
        if (!fits()) throw Error("LAYOUT_COMMIT_OVERFLOW:" + (index + 1));
        fragments[index].push(el);
    };

    // Generate safe fragment builders. Text ranges preserve nested inline markup;
    // math, inline code and images are indivisible. Tables split only between rows,
    // lists between list items; ordered-list numbering remains continuous.
    // Range.cloneContents omits the common ancestor itself. Restore its
    // inline ancestry when both boundaries fall inside the same wrapper.
    const cloneRange = (el, start, end) => {
        const range = document.createRange();
        range.setStart(...start);
        range.setEnd(...end);
        let content = range.cloneContents();
        let ancestor = range.commonAncestorContainer;
        if (ancestor.nodeType !== Node.ELEMENT_NODE) ancestor = ancestor.parentElement;
        while (ancestor !== el) {
            const wrapper = ancestor.cloneNode(false);
            wrapper.append(content);
            content = wrapper;
            ancestor = ancestor.parentElement;
        }
        const clone = cloneBlock(el);
        clone.append(content);
        return clone;
    };
    const rangeParts = el => {
        const positions = [[el, 0]];
        const walk = node => {
            if (node.nodeType === Node.TEXT_NODE) {
                for (const match of node.data.matchAll(/\S+\s*|\s+/gu)) {
                    if (match[0].length > 120) {
                        // Only very long unbroken words need finer safe boundaries.
                        const graphemes = [...new Intl.Segmenter(undefined, {granularity: "grapheme"})
                            .segment(match[0])];
                        for (let i = 32; i < graphemes.length; i += 32)
                            positions.push([node, match.index + graphemes[i].index]);
                    }
                    positions.push([node, match.index + match[0].length]);
                }
                return;
            }
            if (node.nodeType !== Node.ELEMENT_NODE) return;
            if (node !== el && node.matches(".ana-math,img,code,br")) {
                positions.push([node.parentNode, [...node.parentNode.childNodes].indexOf(node) + 1]);
                return;
            }
            [...node.childNodes].forEach(walk);
        };
        walk(el);
        if (positions.length === 1) return null;
        // Last boundary includes closing inline wrappers.
        positions[positions.length - 1] = [el, el.childNodes.length];
        return {
            count: positions.length - 1,
            build(a, b) {
                return cloneRange(el, positions[a], positions[b]);
            }
        };
    };
    const preParts = el => {
        // Preserve the highlighted markup with Range boundaries at actual newlines.
        const positions = [[el, 0]];
        const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
        let node;
        while ((node = walker.nextNode())) {
            for (const match of node.data.matchAll(/\n/gu))
                positions.push([node, match.index + 1]);
        }
        // Avoid an empty trailing fragment if the code ends with a newline.
        if (el.textContent.endsWith("\n") && positions.length > 1)
            positions[positions.length - 1] = [el, el.childNodes.length];
        else positions.push([el, el.childNodes.length]);
        return {
            count: positions.length - 1,
            build(a, b) {
                return cloneRange(el, positions[a], positions[b]);
            }
        };
    };
    const listParts = el => {
        const children = [...el.children];
        return {
            count: children.length,
            build(a, b) {
                const clone = cloneBlock(el);
                if (el.tagName === "OL") clone.start = el.start + a;
                clone.append(...children.slice(a, b).map(n => n.cloneNode(true)));
                return clone;
            }
        };
    };
    const tableParts = el => {
        const rows = [...el.rows];
        return {
            count: rows.length,
            minFirst: Math.min(rows.length, (el.tHead?.rows.length || 0) + 1),
            build(a, b) {
                const clone = el.cloneNode(false);
                let group, parent;
                for (const row of rows.slice(a, b)) {
                    if (parent !== row.parentNode) {
                        parent = row.parentNode;
                        group = parent.cloneNode(false);
                        clone.append(group);
                    }
                    group.append(row.cloneNode(true));
                }
                return clone;
            }
        };
    };
    const partsFor = el => {
        if (el.matches("p")) return rangeParts(el);
        if (el.matches("pre")) return preParts(el);
        if (el.matches("ul,ol,blockquote")) return listParts(el);
        if (el.matches("table")) return tableParts(el);
        return null;
    };

    newPage();
    for (let index = 0; index < blocks.length; index++) {
        const block = blocks[index];
        if (segmentation === "section" && /^H[12]$/.test(block.tagName) && inner.children.length
                && !heading.test(inner.lastElementChild.tagName)) newPage();
        // Move heading chains together with the following block if possible.
        if (heading.test(block.tagName) && inner.children.length
                && !heading.test(inner.lastElementChild.tagName)) {
            let end = index + 1;
            while (end < blocks.length && heading.test(blocks[end].tagName)) end++;
            const chain = blocks.slice(index, end).map(n => n.cloneNode(true));
            const next = blocks[end];
            if (next) {
                const parts = partsFor(next);
                // If the following block is oversized, reserve only its first
                // safe fragment, rather than separating the heading chain.
                chain.push(parts && !fitsOnEmptyPage(next)
                    ? parts.build(0, parts.minFirst || 1) : next.cloneNode(true));
            }
            if (!probe(chain)) newPage();
        }
        if (probe([block.cloneNode(true)])) {
            commit(block, index);
            continue;
        }
        const trailingHeading = heading.test(inner.lastElementChild?.tagName || "");
        const hadContent = !!inner.children.length;
        // For ordinary blocks, prefer an intact block on the next page. For
        // a heading followed by text, try a safe initial fragment on this page.
        if (hadContent && !trailingHeading && fitsOnEmptyPage(block)) {
            newPage();
            commit(block, index);
            continue;
        }
        const parts = partsFor(block);
        let start = 0;
        if (parts && parts.count > 1) {
            while (start < parts.count) {
                // Bracket the page capacity with exponentially growing local
                // probes. Do not repeatedly clone half of a huge remainder.
                // Like the previous binary search, this uses prefix fit as
                // the search predicate; final commit and coverage checks stay.
                let best = start, span = 16;
                let hi = Math.min(parts.count, start + span);
                while (probe([parts.build(start, hi)])) {
                    best = hi;
                    if (hi === parts.count) break;
                    span *= 2;
                    hi = Math.min(parts.count, start + span);
                }
                let lo = best + 1;
                if (best !== hi) hi--;
                while (lo <= hi) {
                    const mid = Math.floor((lo + hi) / 2);
                    if (probe([parts.build(start, mid)])) {
                        best = mid; lo = mid + 1;
                    } else hi = mid - 1;
                }
                if (start === 0 && parts.minFirst && best < parts.minFirst) best = start;
                if (best === start) {
                    if (!inner.children.length) throw Error("LAYOUT_UNSPLITTABLE:" + (index + 1));
                    if (heading.test(inner.lastElementChild.tagName))
                        warnings.push({code: "HEADING_ORPHAN", block: index + 1});
                    newPage();
                    continue;
                }
                commit(parts.build(start, best), index);
                start = best;
                if (start < parts.count) newPage();
            }
            if (fragments[index].length > 1)
                warnings.push({code: "FORCED_SPLIT", block: index + 1,
                    element: block.tagName, fragments: fragments[index].length});
        } else {
            if (inner.children.length) {
                if (heading.test(inner.lastElementChild.tagName))
                    warnings.push({code: "HEADING_ORPHAN", block: index + 1});
                newPage();
            }
            if (!probe([block.cloneNode(true)])) throw Error("LAYOUT_UNSPLITTABLE:" + (index + 1));
            commit(block, index);
        }
    }
    // Validate ordering and actual content coverage independently of placement.
    let previous = 0;
    const info = [];
    for (const sheet of pages.children) {
        const body = sheet.firstElementChild;
        const bounds = body.getBoundingClientRect();
        if (!body.children.length) throw Error("LAYOUT_EMPTY_PAGE");
        const entries = [];
        for (const child of body.children) {
            const id = Number(child.dataset.block);
            if (id < previous || id > previous + 1) throw Error("LAYOUT_ORDER");
            previous = id;
            entries.push({block: id, fragment: Number(child.dataset.fragment)});
            // Check every element and text range; do not hide overflow via CSS.
            const outsideCell = (node, rect) => {
                const cell = node.closest("td,th");
                if (!cell || !rect.width || !rect.height) return false;
                const limit = cell.getBoundingClientRect();
                return rect.left < limit.left - 1.5 || rect.right > limit.right + 1.5
                    || rect.top < limit.top - 1.5 || rect.bottom > limit.bottom + 1.5;
            };
            for (const node of [child, ...child.querySelectorAll("*")]) {
                // KaTeX's accessible MathML is intentionally visually clipped.
                if (node.closest(".katex-mathml")) continue;
                // Stretchy KaTeX glyphs use oversized SVG paths clipped by
                // their SVG viewport. Check the viewport, not its raw paths.
                if (node.ownerSVGElement && node.closest(".katex")) continue;
                for (const rect of node.getClientRects()) {
                    if (outsideCell(node, rect))
                        throw Error("LAYOUT_CELL_OVERFLOW:" + id);
                    if (rect.width && rect.height && (rect.left < bounds.left - 1.5
                        || rect.right > bounds.right + 1.5 || rect.top < bounds.top - 1.5
                        || rect.bottom > bounds.bottom + 1.5))
                        throw Error("LAYOUT_ELEMENT_OVERFLOW:" + id + ":" + node.tagName);
                }
            }
            const walker = document.createTreeWalker(child, NodeFilter.SHOW_TEXT);
            let text;
            while ((text = walker.nextNode())) {
                if (!text.data.trim() || text.parentElement.closest(".katex-mathml")) continue;
                const r = document.createRange();
                r.selectNodeContents(text);
                for (const rect of r.getClientRects()) {
                    if (outsideCell(text.parentElement, rect))
                        throw Error("LAYOUT_CELL_OVERFLOW:" + id);
                    if (rect.left < bounds.left - 1.5 || rect.right > bounds.right + 1.5
                        || rect.top < bounds.top - 1.5 || rect.bottom > bounds.bottom + 1.5)
                        throw Error("LAYOUT_TEXT_OVERFLOW:" + id);
                }
            }
        }
        const last = body.lastElementChild.getBoundingClientRect();
        info.push({number: Number(sheet.dataset.page), blocks: entries,
            used_height: Math.ceil(last.bottom - bounds.top)});
    }
    for (let i = 0; i < originals.length; i++) {
        const pieces = fragments[i].map(signature);
        if (pieces.map(x => x.text).join("") !== originals[i].text
            || JSON.stringify(pieces.flatMap(x => x.ids)) !== JSON.stringify(originals[i].ids))
            throw Error("LAYOUT_COVERAGE:" + (i + 1));
        if (JSON.stringify(mergeRuns(fragments[i].flatMap(el => structure(el))))
                !== JSON.stringify(originalStructures[i]))
            throw Error("LAYOUT_STRUCTURE:" + (i + 1));
    }
    if (previous !== blocks.length) throw Error("LAYOUT_COVERAGE");
    // Never expose internal validation identities in the static publication.
    pages.querySelectorAll("[" + identity + "]").forEach(el => el.removeAttribute(identity));
    return {pages: info, block_count: blocks.length, warnings, coverage: "verified",
        signatures: originals, html: pages.outerHTML};
})
