UPDATE gp_data
SET gp_name = LEFT(gp_name, CHAR_LENGTH(gp_name) - 2)
WHERE BINARY RIGHT(gp_name, 2) = '.P';
