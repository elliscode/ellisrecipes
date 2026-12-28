// Shared by the main page and the recipe pages.
// This has to run on KaiOS 2.5 (Firefox 48), so no async functions, object spread or String.padStart here.
function escapeHtml(text) {
    return text.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;').replace(/'/g, '&#x27;');
}
function fetchText(url, onSuccess, onError) {
    const request = new XMLHttpRequest();
    request.open('GET', url);
    request.overrideMimeType('text/plain; charset=utf-8');
    request.onload = () => {
        if (request.status == 200) {
            onSuccess(request.responseText);
        } else {
            onError();
        }
    };
    request.onerror = onError;
    request.send();
}
// Turns a recipe's markdown into the contents of its card. render_lines in lambda/lambda_function.py has the same
// line rules, for the recipe pages.
function formatRecipe(markdown, cardId, markdownUrl, pageUrl) {
    let inList = false;
    let servings = '1';
    let link = '';
    let tags = [];
    let content = '';
    const lines = markdown.replace(/<!--[^]*?-->/g, '').split(/\r\n|\r|\n/);
    for (let i = 0; i < lines.length; i++) {
        const line = escapeHtml(lines[i].trim());
        if (!line) {
            continue;
        }
        if (!line.startsWith('-') && inList) {
            content += '</ul>';
            inList = false;
        }
        const heading = /^(#{1,4}) /.exec(line);
        if (heading) {
            const level = heading[1].length;
            if (level > 1) { // the title is already on the card
                content += `<h${level + 2}>${line.replace(/^[# ]+|[# ]+$/g, '')}</h${level + 2}>`;
            }
        } else if (line.startsWith('Servings:')) {
            servings = line.substring(9).trim();
        } else if (line.startsWith('Category:')) {
            continue;
        } else if (line.startsWith('Link:')) {
            link = line.substring(5).trim();
        } else if (line.startsWith('Tags:')) {
            tags = line.substring(5).split(',').map(x=>x.trim()).filter(Boolean);
        } else {
            const isItem = line.startsWith('-');
            if (isItem && !inList) {
                content += '<ul>';
                inList = true;
            }
            let text = isItem ? line.replace(/^[- ]+|[- ]+$/g, '') : line;
            text = text.replace(/`([0-9/.\s]+)`/g, '<span originalvalue="$1" class="quantity">$1</span>');
            content += isItem ? `<li>${text}</li>` : `<p>${text}</p>`;
        }
    }
    if (inList) {
        content += '</ul>';
    }
    let html = '<div class="servings"><label>Servings: </label>';
    html += `<input originalvalue="${servings}" type="tel" onkeydown="forceToDecimal(event)" >`;
    html += `<img class="reset" src="img/reset.png" related="${cardId}">`;
    html += `<img class="halve" src="img/divide_by_two.png" related="${cardId}">`;
    html += `<img class="double" src="img/times_two.png" related="${cardId}"></div>`;
    if (pageUrl) {
        html += `<p class="full-page"><a href="${escapeHtml(pageUrl)}">Full page</a></p>`;
    }
    html += content;
    html += '<div class="close-div"><button class="close-recipe">&times;</button></div>';
    html += `<a href="${escapeHtml(markdownUrl)}"><img class="copy" src="img/copy.png" related="${cardId}"></a>`;
    html += `<img class="ellis" src="img/print.png" related="${cardId}">`;
    html += `<img class="share" src="img/share_button.png" related="${cardId}">`;
    if (/^https?:/i.test(link)) {
        html += `<a class="source" href="${link}"><img class="link" src="img/link.png"></a>`;
    }
    if (tags.length > 0) {
        html += `<div class="tags">${tags.map(x=>`<span class="tag">${x}</span>`).join('')}</div>`;
    }
    return { servings: servings, html: html };
}
// The element a recipe is in: a card on the main page, or the whole recipe on its own page.
function findCard(element) {
    return element.closest('[servings]');
}
function modifyRecipe(card, multiplier) {
    const quantities = Array.from(card.getElementsByClassName('quantity'));
    for (let i = 0; i < quantities.length; i++) {
        const quantity = quantities[i];
        let ogValue = quantity.getAttribute('originalValue');
        if(!ogValue) {
            ogValue = '1';
        }
        let computedValue  = 0;
        const result = /(\d+)\/(\d+)/.exec(ogValue);
        if(result) {
            computedValue = (parseFloat(result[1]) / parseFloat(result[2])) * multiplier;
        } else {
            computedValue = parseFloat(ogValue) * multiplier;
        }
        (quantity ).innerText = toFractionIfApplicable(computedValue);
    }
}
function toFractionIfApplicable(value) {
    const roundedValue  = Math.round(value * 1e5) / 1e5;
    if(fractionMap.has(roundedValue)) {
        return fractionMap.get(roundedValue);
    }
    let output = roundedValue.toString();
    if (output.includes('.') && output.length > 6) {
        output = roundedValue.toFixed(4);
    }
    return output;
}
function modifyRecipeByCallback(ev) {
    const input = (ev.target );
    const card = findCard(ev.target);
    let numerator = parseFloat(input.value);
    const denominator = parseFloat(card.getAttribute('servings'));
    if (isNaN(numerator)) {
        numerator = denominator;
    }
    modifyRecipe(card, numerator / denominator);
}
function resetRecipe(ev) {
    const card = findCard(ev.target);
    const input = card.querySelector(`input[originalvalue]`);
    const denominator = parseFloat(card.getAttribute('servings'));
    const numerator = denominator;
    modifyRecipe(card, numerator / denominator);
    input.value = numerator.toString();
}
function halveRecipe(ev) {
    const card = findCard(ev.target);
    const input = card.querySelector(`input[originalvalue]`);
    let numerator = parseFloat(input.value);
    const denominator = parseFloat(card.getAttribute('servings'));
    if (isNaN(numerator)) {
        numerator = denominator;
    }
    numerator = numerator / 2;
    modifyRecipe(card, numerator / denominator);
    input.value = numerator.toString();
}
function doubleRecipe(ev) {
    const card = findCard(ev.target);
    const input = card.querySelector(`input[originalvalue]`);
    let numerator = parseFloat(input.value);
    const denominator = parseFloat(card.getAttribute('servings'));
    if (isNaN(numerator)) {
        numerator = denominator;
    }
    numerator = numerator * 2;
    modifyRecipe(card, numerator / denominator);
    input.value = numerator.toString();
}
const fractionMap = new Map();
for(let i = 2; i <= 64; i++) {
    for(let j = 1; j < i; j++) {
        const roundedValue = Math.round((j / i) * 1e5)/1e5;
        if(fractionMap.has(roundedValue)) {
            continue;
        }
        const fractionString = j.toString() + '/' + i.toString();
        fractionMap.set(roundedValue, fractionString);
    }
}
function printRecipe(ev) {
    window.print();
}
function shareRecipe(ev) {
    // A recipe's own page says what its address is. On the main page, link to the card.
    const canonical = document.querySelector('link[rel="canonical"]');
    const card = findCard(ev.target);
    const text = canonical ? canonical.href : 'https://recipes.elliscode.com/#' + card.id;
    if (navigator.userAgent.includes('KAIOS/')) {
        let msgText = `${text}`;
        const smsLink = document.createElement("a");
        smsLink.style.display = "block";
        smsLink.href = "sms://?&body=" + encodeURIComponent(msgText);
        smsLink.click();
    } else {
        navigator.clipboard.writeText(text);
        displayAlert('Copied link for ' + card.querySelector('h1, h3.title').textContent + ' to clipboard', ['lightgreen']);
    }
}
let copyTimeout = undefined;
function displayAlert(alertText, cssClasses) {
    const info = document.getElementById('info');
    info.style.display = 'inline-block';
    info.innerText = alertText;
    const existingCssClasses = Array.from(info.classList);
    for (let i = 0; i < existingCssClasses.length; i++) {
        const cssClass = existingCssClasses[i];
        info.classList.remove(cssClass);
    }
    for (let i = 0; i < cssClasses.length; i++) {
        const classToAdd = cssClasses[i];
        info.classList.add(classToAdd);
    }
    startGradualFade(info, copyTimeout);
}
let timeout = undefined;
function startGradualFade(element, timeout) {
    element.style.opacity = '1';
    clearTimeout(timeout);
    timeout = setTimeout(gradualFade, 1500, element, timeout);
};
function gradualFade(element, timeout) {
    const newVal = parseFloat(element.style.opacity) - 0.01;
    if (newVal > 0) {
        element.style.opacity = newVal.toString();
        timeout = setTimeout(gradualFade, 10, element, timeout);
    } else {
        element.style.display = 'none';
        timeout = undefined;
    }
};
function forceToDecimal(event) {
    let textBox = event.target;
    textBox.value = textBox.value.replace(/[^\d]+/g, ".");
}
// Both addresses serve these same files, so visitors to the old one are told about the new one.
// Shown on every visit on purpose. The styles are here so they can't get out of step with a cached stylesheet.
function showAddressChangeModal() {
    if (!/(^|\.)ellisrecipes\.com$/i.test(window.location.hostname)) {
        return;
    }
    const newAddress = 'https://recipes.elliscode.com';
    const overlay = document.createElement('div');
    overlay.id = 'address-change';
    overlay.innerHTML = `
        <style>
            #address-change {
                position:fixed; top:0; right:0; bottom:0; left:0; z-index:2000; overflow:auto;
                display:flex; padding:16px; background-color:rgba(64, 64, 64, 0.6);
            }
            #address-change > div {
                margin:auto; min-width:0; max-width:420px; padding:20px; box-sizing:border-box;
                background-color:white; border:2px #70c8d8 solid; border-radius:10px;
            }
            #address-change h2 { margin:0 0 10px 0; padding:0; border:none; }
            #address-change p { margin:0 0 20px 0; font-size:18px; line-height:1.4; overflow-wrap:break-word; }
            #address-change button {
                display:block; margin-left:auto; padding:10px 30px; font-size:20px; color:black; cursor:pointer;
                background-color:#d8f5fa; border:2px #70c8d8 solid; border-radius:10px;
            }
            @media (max-width: 320px) {
                #address-change { padding:8px; }
                #address-change > div { padding:12px; }
                #address-change h2 { font-size:20px; }
                #address-change p { margin-bottom:12px; font-size:15px; }
            }
            @media print { #address-change { display:none; } }
        </style>
        <div role="dialog" aria-modal="true" aria-labelledby="address-change-title">
            <h2 id="address-change-title">We have changed our address</h2>
            <p>We updated our web address to <a href="${newAddress}">${newAddress}</a>, if you have this website
            bookmarked, please update your bookmarks</p>
            <button type="button">OK</button>
        </div>`;
    const button = overlay.querySelector('button');
    overlay.addEventListener('click', (ev) => {
        if (ev.target === overlay || ev.target === button) {
            overlay.remove();
        }
    });
    document.body.appendChild(overlay);
    button.focus();
    // With a recipe in the URL, the browser moves the focus when the page finishes loading, so take it back.
    window.addEventListener('load', () => setTimeout(() => button.focus(), 0));
}
// Listens on the document, because a card's controls don't exist until it has been opened.
function bindRecipeControls() {
    const clicks = {
        'img.reset': resetRecipe,
        'img.halve': halveRecipe,
        'img.double': doubleRecipe,
        'img.ellis': printRecipe,
        'img.share': shareRecipe,
    };
    document.addEventListener('click', (ev) => {
        Object.keys(clicks).filter(x=>ev.target.matches(x)).forEach(x=>clicks[x](ev));
    });
    document.addEventListener('input', (ev) => {
        if (ev.target.matches('input[originalvalue]')) {
            modifyRecipeByCallback(ev);
        }
    });
}
