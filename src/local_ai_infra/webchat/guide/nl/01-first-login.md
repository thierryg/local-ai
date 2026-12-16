# Eerste aanmelding {#first-login}

Uw beheerder maakt uw account aan. U ontvangt:

- een **uitnodigingslink** (`/_auth/link/...`): open deze, kies uw wachtwoord en meld u daarna aan. De
  link werkt één keer en verloopt (standaard na 48 uur); vraag een nieuwe aan als deze is verlopen;
- of een **tijdelijk wachtwoord**: meld u daarmee aan en kies direct uw eigen wachtwoord (de
  chat vraagt daar als eerste om).

Meld u aan met uw **gebruikersnaam of uw e-mailadres** en uw wachtwoord. Na vijf mislukte
pogingen wordt het aanmelden een tijdje geblokkeerd (de wachttijd verdubbelt telkens); dit beschermt uw
account tegen het raden van wachtwoorden.
<!-- if mfa -->

Als uw account een tweede factor vereist, wordt na het wachtwoord om een 6-cijferige code gevraagd
(zie [Tweestapsverificatie](#two-factor-authentication)).
<!-- endif -->

Uw sessie eindigt na een periode van inactiviteit en in elk geval na enkele uren: meld u dan
opnieuw aan. Gebruik **Afmelden** (rechtsboven, of in het meldingenpaneel op een klein scherm) op een gedeelde computer.
<!-- if sso -->

## Aanmelden met SSO {#sign-in-with-sso}

Uw organisatie kan u ook laten aanmelden via haar eigen identiteitsprovider (single sign-on).
De aanmeldpagina toont dan een knop **Aanmelden met ...** met de naam van uw organisatie:

1. Kies **Aanmelden met ...**. Uw browser gaat naar de aanmeldpagina van uw organisatie.
2. Meld u daar aan zoals gewoonlijk (met de tweede factor als daarom wordt gevraagd).
3. U keert aangemeld terug naar de chat. Bij uw eerste aanmelding wordt uw account aangemaakt op basis van
   de gegevens van de identiteitsprovider (naam, e-mailadres, groepen).

Met single sign-on:

- hebt u **geen chatwachtwoord**: wijzig of herstel uw wachtwoord bij uw organisatie
  (de wachtwoordpagina's van de chat zijn niet op u van toepassing);
- komen uw naam en e-mailadres van de identiteitsprovider en worden ze bij elke aanmelding bijgewerkt;
- kan de chat bij **Afmelden** ook uw sessie bij de identiteitsprovider beëindigen;
- wordt u bij het aanmaken van een persoonlijk API-token of het uitschakelen van de tweede factor gevraagd zich opnieuw aan te melden
  met single sign-on als uw laatste aanmelding meer dan enkele minuten geleden is.

Als de chat meldt dat er al een account met uw e-mailadres bestaat, had u eerder een lokaal
chataccount: vraag uw beheerder dit te koppelen aan uw single sign-on-identiteit (uw
gesprekken en tokens blijven behouden). Als u wordt geweigerd, zit uw account mogelijk niet in een groep
die de chat mag gebruiken: neem contact op met uw beheerder.
<!-- endif -->
