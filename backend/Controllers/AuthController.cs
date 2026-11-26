using System.IdentityModel.Tokens.Jwt;
using System.Security.Claims;
using System.Text;
using Dapper;
using Microsoft.AspNetCore.Mvc;
using Microsoft.Data.SqlClient;
using Microsoft.IdentityModel.Tokens;

namespace TradeLab.Controllers;

[ApiController]
[Route("api/[controller]")]
public class AuthController : ControllerBase
{
    private readonly IConfiguration _configuration;
    private readonly ILogger<AuthController> _logger;
    private readonly string _connectionString;

    public AuthController(IConfiguration configuration, ILogger<AuthController> logger)
    {
        _configuration = configuration;
        _logger = logger;
        _connectionString = configuration.GetConnectionString("TradingDatabase")!;
    }

    [HttpPost("login")]
    public async Task<IActionResult> Login([FromBody] LoginRequest request)
    {
        if (string.IsNullOrWhiteSpace(request.Email) || string.IsNullOrWhiteSpace(request.Password))
            return BadRequest(new { message = "Email and password are required" });

        using var conn = new SqlConnection(_connectionString);
        var user = await conn.QuerySingleOrDefaultAsync<UserRecord>(
            "SELECT user_id AS UserId, email AS Email, password_hash AS PasswordHash, first_name AS FirstName FROM users WHERE email = @Email AND is_active = 1",
            new { Email = request.Email.Trim().ToLower() });

        if (user == null || string.IsNullOrEmpty(user.PasswordHash))
        {
            _logger.LogWarning("Login failed: user not found or no password set for {Email}", request.Email);
            return Unauthorized(new { message = "Invalid email or password" });
        }

        if (!BCrypt.Net.BCrypt.Verify(request.Password, user.PasswordHash))
        {
            _logger.LogWarning("Login failed: incorrect password for {Email}", request.Email);
            return Unauthorized(new { message = "Invalid email or password" });
        }

        var token = GenerateJwtToken(user);
        var expirationDays = _configuration.GetValue<int>("Jwt:ExpirationDays", 7);
        var expiresAt = DateTime.UtcNow.AddDays(expirationDays);

        // Update last_login
        await conn.ExecuteAsync(
            "UPDATE users SET last_login = @Now WHERE user_id = @UserId",
            new { Now = DateTime.UtcNow, UserId = user.UserId });

        _logger.LogInformation("User {Email} logged in successfully", user.Email);

        return Ok(new
        {
            token,
            expiresAt,
            email = user.Email,
            firstName = user.FirstName
        });
    }

    private string GenerateJwtToken(UserRecord user)
    {
        var secret = _configuration["Jwt:Secret"]!;
        var issuer = _configuration["Jwt:Issuer"] ?? "TradeLab";
        var audience = _configuration["Jwt:Audience"] ?? "TradeLab";
        var expirationDays = _configuration.GetValue<int>("Jwt:ExpirationDays", 7);

        var key = new SymmetricSecurityKey(Encoding.UTF8.GetBytes(secret));
        var credentials = new SigningCredentials(key, SecurityAlgorithms.HmacSha256);

        var claims = new[]
        {
            new Claim(ClaimTypes.NameIdentifier, user.UserId.ToString()),
            new Claim(ClaimTypes.Email, user.Email),
            new Claim(ClaimTypes.Name, user.FirstName ?? user.Email)
        };

        var token = new JwtSecurityToken(
            issuer: issuer,
            audience: audience,
            claims: claims,
            expires: DateTime.UtcNow.AddDays(expirationDays),
            signingCredentials: credentials);

        return new JwtSecurityTokenHandler().WriteToken(token);
    }
}

public class LoginRequest
{
    public string Email { get; set; } = string.Empty;
    public string Password { get; set; } = string.Empty;
}

public class UserRecord
{
    public int UserId { get; set; }
    public string Email { get; set; } = string.Empty;
    public string? PasswordHash { get; set; }
    public string? FirstName { get; set; }
}
