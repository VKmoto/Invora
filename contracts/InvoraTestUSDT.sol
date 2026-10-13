// SPDX-License-Identifier: MIT
pragma solidity ^0.8.0;

/// @title Тестовый TRC20-токен для репетиции Invora в сети Nile
///
/// Зачем свой токен: в тестовой сети нет настоящего USDT, а взять чужой
/// нельзя — чужим токеном не начеканить себе сумму для проверки.
///
/// Токен намеренно безвластный: `mint` открыт всем. Это тестовая сеть,
/// реальной ценности у токена нет, а лишний владелец означал бы лишний
/// приватный ключ, который можно потерять. В mainnet так делать нельзя.
///
/// `decimals = 6` выбран специально: столько же у настоящего USDT в Tron.
/// С другим числом репетиция проверяла бы не тот код пересчёта сумм.
contract InvoraTestUSDT {
    string public name = "Invora Test USDT";
    string public symbol = "tUSDT";
    uint8 public decimals = 6;
    uint256 public totalSupply;

    mapping(address => uint256) public balanceOf;
    mapping(address => mapping(address => uint256)) public allowance;

    event Transfer(address indexed from, address indexed to, uint256 value);
    event Approval(address indexed owner, address indexed spender, uint256 value);

    /// @notice Начеканить токенов. Открыт всем — это тестовая сеть.
    function mint(address to, uint256 amount) external {
        require(to != address(0), "mint to zero");
        totalSupply += amount;
        balanceOf[to] += amount;
        emit Transfer(address(0), to, amount);
    }

    function transfer(address to, uint256 amount) external returns (bool) {
        _move(msg.sender, to, amount);
        return true;
    }

    function approve(address spender, uint256 amount) external returns (bool) {
        allowance[msg.sender][spender] = amount;
        emit Approval(msg.sender, spender, amount);
        return true;
    }

    function transferFrom(address from, address to, uint256 amount) external returns (bool) {
        uint256 allowed = allowance[from][msg.sender];
        require(allowed >= amount, "allowance too low");
        if (allowed != type(uint256).max) {
            allowance[from][msg.sender] = allowed - amount;
        }
        _move(from, to, amount);
        return true;
    }

    function _move(address from, address to, uint256 amount) private {
        require(to != address(0), "transfer to zero");
        uint256 balance = balanceOf[from];
        require(balance >= amount, "balance too low");
        balanceOf[from] = balance - amount;
        balanceOf[to] += amount;
        emit Transfer(from, to, amount);
    }
}
