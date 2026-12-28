let scrollPos = undefined;
function showRecipe(card) {
    scrollPos = window.scrollY;
    const wrapper = document.getElementById('wrapper');
    wrapper.style.display = 'none';
    const pins = Array.from(card.getElementsByClassName('pin'));
    for (let i = 0; i < pins.length; i++) {
        const pin = pins[i];
        pin.style.display = 'none';
    }
    card.querySelector('.content').style.display = 'block';
    loadRecipe(card);
    card.classList.add('fullscreen');
    const placeholder = document.createElement('div');
    placeholder.setAttribute('id', 'placeholder');
    card.parentElement.insertBefore(placeholder, card);
    document.body.appendChild(card);
    setTimeout(()=>{ window.scrollTo(0, 0) }, 10);
    const title = card.getElementsByTagName('h3')[0].innerText.trim();
    document.title = title;
}
// The page only has the titles. The rest of a recipe is fetched from its markdown file the first time it is opened.
function loadRecipe(card) {
    if (card.hasAttribute('loaded')) {
        return;
    }
    const contentDiv = card.querySelector('.content');
    const closeButton = '<div class="close-div"><button class="close-recipe">&times;</button></div>';
    contentDiv.innerHTML = `<p>Loading...</p>${closeButton}`;
    const url = card.getAttribute('data-md');
    fetchText(url, (markdown) => {
        const recipe = formatRecipe(markdown, card.id, url.split('?')[0], card.getAttribute('data-page'));
        card.setAttribute('servings', recipe.servings);
        card.setAttribute('loaded', 'true');
        contentDiv.innerHTML = recipe.html;
        contentDiv.querySelector('input[originalvalue]').value = recipe.servings;
    }, () => {
        contentDiv.innerHTML = `<p>This recipe could not be loaded.</p><p><button class="retry">Try again</button></p>${closeButton}`;
    });
}
function showRecipeCallback(ev) {
    if (ev.target.tagName.toLowerCase() == 'h3') {
        const card = findParentWithClass(ev.target, 'card');
        showRecipe(card);
        const cardId = card.id;
        if (!navigator.userAgent.includes('KAIOS/')) {
            window.removeEventListener('hashchange', showRecipeInUrl);
            history.pushState("", "", window.location.pathname + window.location.search + '#' + cardId);
            window.addEventListener('hashchange', showRecipeInUrl);
        }
        for (let selected of Array.from(document.getElementsByClassName('selected'))) {
            selected.classList.remove('selected');
        }
    }
}
function closeRecipeCallback(ev) {
    if(ev.target instanceof HTMLButtonElement) {
        const card = findParentWithClass(ev.target, 'card');
        closeRecipe(card);
    }
    if (!navigator.userAgent.includes('KAIOS/')) {
        window.removeEventListener('hashchange', showRecipeInUrl);
        history.replaceState("", "", window.location.pathname + window.location.search);
        window.addEventListener('hashchange', showRecipeInUrl);
    }
}
function closeRecipes() {
    const cards = Array.from(document.getElementsByClassName('card'));
    for(let i = 0; i < cards.length; i++) {
        const card = cards[i];
        if(card.classList.contains('fullscreen')) {
            closeRecipe(card );
        }
    }
}
function closeRecipe(card) {
    const wrapper = document.getElementById('wrapper') ;
    wrapper.style.display = '';
    const contentDiv = card.querySelector('.content');
    const pins = Array.from(card.getElementsByClassName('pin'));
    for (let i = 0; i < pins.length; i++) {
        const pin = pins[i];
        pin.style.display = '';
    }
    contentDiv.style.display = 'none';
    card.classList.remove('fullscreen');
    const placeholder = document.getElementById('placeholder') ;
    placeholder.parentElement.insertBefore(card, placeholder);
    placeholder.remove();
    window.scrollTo(0, scrollPos);
    document.title = 'Ellis Recipes';
}
// Every recipe's words, by card id. Until it has loaded, the search only matches titles.
let searchIndex = undefined;
let searchIndexRequested = false;
function loadSearchIndex() {
    if (searchIndexRequested) {
        return;
    }
    searchIndexRequested = true;
    const search = document.getElementById('search');
    fetchText(search.getAttribute('data-index'), (json) => {
        searchIndex = JSON.parse(json);
        searchBackend(search);
    }, () => {
        searchIndexRequested = false;
    });
}
function searchBackend(search) {
    scheduleSaveSearch();
    const hides = Array.from(document.getElementsByClassName('hide'));
    for (let i = 0; i < hides.length; i++) {
        const element = hides[i];
        element.classList.remove('hide');
    }
    const searchValue = search.value;
    if (!searchValue) {
        return;
    }
    const searchTexts = searchValue.toLowerCase().split(/\s+/).filter(Boolean);
    const recipesDiv = document.getElementById('recipes');
    let previousGroup = undefined;
    let anyShownInGroup = false;
    const children = Array.from(recipesDiv.children);
    for (let i = 0; i < children.length; i++) {
        const child = children[i];
        if (child.tagName.toLowerCase() == 'h2') {
            if (previousGroup && !anyShownInGroup) {
                previousGroup.classList.add('hide');
            }
            const group = child;
            previousGroup = group;
            anyShownInGroup = false;
        } else if (child.tagName.toLowerCase() == 'div' && child.classList.contains('card')) {
            const card = child;
            const textContent = (searchIndex && searchIndex[card.id]) || card.querySelector('.title').textContent.toLowerCase();
            let findCount = 0;
            for (let j = 0; j < searchTexts.length; j++) {
                const searchText = searchTexts[j];
                if (textContent.includes(searchText.toLowerCase())) {
                    findCount++;
                }
            }
            if (findCount == searchTexts.length) {
                anyShownInGroup = true;
            } else {
                card.classList.add('hide');
            }
        }
    }
    if (previousGroup && !anyShownInGroup) {
        previousGroup.classList.add('hide');
    }
}
function executeSearch(ev) {
    const search = ev.target;
    searchBackend(search);
}
function clearSearch(ev) {
    const searchElement = document.getElementById('search');
    const search = searchElement;
    search.value = '';
    searchBackend(search);
}
let saveSearchCallback = undefined;
function scheduleSaveSearch() {
    clearTimeout(saveSearchCallback);
    saveSearchCallback = setTimeout(saveSearchToLocalStorage, 1000);
}
function saveSearchToLocalStorage() {
    const search = document.getElementById('search');
    window.localStorage.setItem('ellis-recipes-search-term', search.value);
}
function loadSearchTermFromLocalStorage() {
    const searchTerm = window.localStorage.getItem('ellis-recipes-search-term');
    if (searchTerm) {
        const search = document.getElementById('search');
        search.value = searchTerm;
        loadSearchIndex();
        searchBackend(search);
    }
}
function showRecipeInUrl() {
    const cardId = decodeURIComponent(window.location.hash.substring(1));
    closeRecipes();
    if (!!cardId) {
        const card = document.getElementById(cardId);
        if (!!card) {
            card.classList.remove('hide');
            showRecipe(card);
        }
    }
    if (!navigator.userAgent.includes('KAIOS/')) {
        window.addEventListener('hashchange', showRecipeInUrl);
    }
}
function addCallback(selector, eventType, func) {
    let items = Array.from(document.querySelectorAll(selector));
    if (!items) {
        items = [];
    }
    for(let i = 0; i < items.length; i++) {
        let item = items[i];
        item.addEventListener(eventType, func);
    }
}
function callButtonToFocus(event) {
    if (document.activeElement && document.activeElement.tagName.toLowerCase() === 'input') {
        return;
    }
    if (event.key === 'Call') {
        let visibleInputs = Array.from(document.querySelectorAll('input')).filter(x=>x.offsetParent!=null);
        if (visibleInputs.length > 0) {
            visibleInputs[0].focus();
        }
    }
}
addCallback('h3.title', 'click', showRecipeCallback);
addCallback('input#search', 'input', executeSearch);
addCallback('input#search', 'focus', loadSearchIndex);
addCallback('button#search-clear', 'click', clearSearch);
document.addEventListener('click', (ev) => {
    if (ev.target.matches('button.close-recipe')) {
        closeRecipeCallback(ev);
    } else if (ev.target.matches('button.retry')) {
        loadRecipe(findParentWithClass(ev.target, 'card'));
    }
});
document.addEventListener('keypress', callButtonToFocus);
bindRecipeControls();
loadSearchTermFromLocalStorage();
showRecipeInUrl();
showAddressChangeModal();
