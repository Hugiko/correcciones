// Envío de los avisos de la app de correcciones desde TU Gmail.
// Pégalo en https://script.google.com (Nuevo proyecto), guarda y pulsa Implementar → Nueva implementación →
// tipo «Aplicación web» · Ejecutar como: «Yo» · Quién tiene acceso: «Cualquier usuario».
const SECRETO = '__SECRETO__';

function doPost(e) {
  const d = JSON.parse(e.postData.contents);
  if (d.secreto !== SECRETO) return responder({ ok: false, error: 'secreto incorrecto' });
  try {
    MailApp.sendEmail({ to: d.to, subject: d.subject, htmlBody: d.html, body: d.text, name: d.nombre || 'Correcciones' });
    return responder({ ok: true, restantes: MailApp.getRemainingDailyQuota() });
  } catch (err) {
    return responder({ ok: false, error: String(err) });
  }
}

// Ejecútala una vez desde el editor (botón ▶) para que Google te pida el permiso de enviar correos.
function probar() {
  MailApp.sendEmail(Session.getActiveUser().getEmail(), 'Prueba de Correcciones', 'El script ya puede enviar correos.');
}

function responder(obj) {
  return ContentService.createTextOutput(JSON.stringify(obj)).setMimeType(ContentService.MimeType.JSON);
}
