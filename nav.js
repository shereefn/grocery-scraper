document.addEventListener("DOMContentLoaded", () => {
    const isFoodPage = window.location.pathname.includes("/food");

    const headerHTML = `
      <div class="navbar">
        <div class="nav-left">
          <button class="hamburger" onclick="toggleSidebar()">&#9776;</button>
          
          <div class="brand-group">
            <a href="https://godeals.me" class="brand-logo-link" aria-label="GoDeals Home" title="GoDeals Home">
              <img src="/logo.svg" alt="GoDeals" class="brand-logo" width="146" height="34">
            </a>
            <select id="nav-city-select" class="nav-city-dropdown" aria-label="Select City">
              <option value="riyadh">Riyadh</option>
            </select>
          </div>
        </div>
        
        <div class="nav-center">
          <div class="search-container">
              <input type="text" id="filter-product" placeholder="${isFoodPage ? 'Search for amazing food deals...' : 'Search for amazing grocery deals...'}" oninput="applyFilters()">
          </div>
        </div>
      
        <div class="nav-right">
          <a href="/" class="tab-btn ${!isFoodPage ? 'active' : 'inactive'}">🛒 Groceries</a>
          <a href="/food" class="tab-btn ${isFoodPage ? 'active' : 'inactive'}">🍽️ Food</a>
        </div>
      </div>
    `;

    document.body.insertAdjacentHTML("afterbegin", headerHTML);

    const footerHTML = `
      <footer class="site-footer" aria-label="Source Attribution and Legal">
        <div>
          Deals are aggregated from public listings on
          <a href="https://d4donline.com/en/saudi-arabia/riyadh/offers" target="_blank" rel="noopener noreferrer nofollow">D4D Online</a>,
          <a href="https://ananinja.com/sa/en/restaurants" target="_blank" rel="noopener noreferrer nofollow">Ninja KSA</a>, and
          <a href="https://www.ootlah.com/en/sa-restaurants-offers-riyadh-province-riyadh.html" target="_blank" rel="noopener noreferrer nofollow">Ootlah</a>.
          All brand names, logos, and product images belong to their respective owners.
        </div>
        <div class="site-footer-links">
          <a href="https://godeals.me">GoDeals Home</a>
          <a href="https://godeals.me/about.html">About</a>
          <a href="https://godeals.me/privacy.html">Privacy</a>
          <a href="https://godeals.me/terms.html">Terms &amp; Removal Requests</a>
        </div>
      </footer>
    `;
    document.body.insertAdjacentHTML("beforeend", footerHTML);

    const cityDropdown = document.getElementById('nav-city-select');
    if(cityDropdown) {
        // Read current subdomain (e.g. "riyadh")[cite: 2]
        const currentHostname = window.location.hostname;
        const currentCity = currentHostname.split('.')[0];
        
        // Auto-select correct dropdown item[cite: 2]
        Array.from(cityDropdown.options).forEach(option => {
          if (option.value === currentCity) {
            option.selected = true;
          }
        });

        // Handle redirection on city change[cite: 2]
        cityDropdown.addEventListener('change', (e) => {
          const selectedCity = e.target.value;
          if (selectedCity && selectedCity !== currentCity) {
            window.location.href = `https://${selectedCity}.godeals.me`;
          }
        });
    }
});
