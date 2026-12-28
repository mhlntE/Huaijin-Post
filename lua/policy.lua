-- Notification is permitted by default. The post office still checks authorization.
return function(kind, age_ms, attempts)
  return "notify"
end
