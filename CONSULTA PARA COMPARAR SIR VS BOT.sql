SELECT asesor, SUM(bot) AS bot1, SUM(prop2) AS sir, SUM(BOT)-SUM(PROP2) AS DIF
FROM (
    SELECT asesor, COUNT(*) AS bot, 0 AS prop2
    FROM propiedades
    GROUP BY asesor

    UNION ALL

    SELECT asesor, 0, COUNT(*)
    FROM propiedades2
    GROUP BY asesor
) AS sub
GROUP BY asesor

UNION ALL

SELECT 'TOTAL', 
    (SELECT COUNT(*) FROM propiedades), 
    (SELECT COUNT(*) FROM propiedades2),
    (SELECT COUNT(*) FROM propiedades) -
    (SELECT COUNT(*) FROM propiedades2)

ORDER BY asesor;