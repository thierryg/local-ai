<!-- if mfa -->
# Tweestapsverificatie {#two-factor-authentication}

Een tweede factor beschermt uw account, ook als uw wachtwoord uitlekt: na het wachtwoord
vraagt de aanmelding om een 6-cijferige code uit een authenticator-app (elke TOTP-app: Aegis, FreeOTP,
Google Authenticator, Microsoft Authenticator, 1Password, Bitwarden...).

## Instellen {#set-it-up}

1. Open [Mijn account](/_auth/account) en kies **Tweestapsverificatie inschakelen** (als
   uw beheerder dit verplicht stelt, stuurt de chat u direct na het aanmelden naar deze pagina).
2. Scan de QR-code met uw app of typ de geheime sleutel die eronder staat.
3. Voer ter bevestiging de 6-cijferige code in die de app toont.
4. **Bewaar de herstelcodes**, die één keer worden getoond: elke code vervangt eenmalig een code wanneer uw
   telefoon kwijt of kapot is. Bewaar ze in een wachtwoordbeheerder of op papier, niet op de telefoon.

## Herstelcodes en een verloren telefoon {#recovery-codes-and-a-lost-phone}

Wanneer om de code wordt gevraagd, kunt u een herstelcode typen in plaats van de 6-cijferige code. Via
[Mijn account](/_auth/account) kunt u nieuwe herstelcodes genereren (de oude werken dan niet
meer). Zonder telefoon en zonder herstelcodes vraagt u uw beheerder om uw tweede factor
opnieuw in te stellen.

## Uitschakelen {#turn-it-off}

Als het voor u optioneel is, kunt u het uitschakelen via [Mijn account](/_auth/account) (wachtwoord en een
actuele code vereist). Als uw beheerder of uw groep het verplicht stelt, kan het niet worden
uitgeschakeld.
<!-- endif -->
